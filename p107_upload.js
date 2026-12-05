'use strict';
const filesInput = document.querySelector('#p107-files');
const previews = document.querySelector('#p107-photos');
const status = document.querySelector('#p107-status');
const progress = document.querySelector('#p107-progress');
const percent = document.querySelector('#p107-percent');
const start = document.querySelector('#p107-start');
const cancel = document.querySelector('#p107-cancel');
const limit = 10 * 1024 * 1024;
let active;
let main = 1;
let urls = [];

async function api(path, options) {
    const response = await fetch(path, {credentials: 'same-origin', ...options});
    const result = await response.json().catch(() => ({}));
    if (!response.ok) {
        throw new Error(result.error || (response.status === 401
            ? 'Увійдіть знову та продовжіть завантаження.'
            : 'Сервер не підтвердив запит. Спробуйте ще раз.'));
    }
    return result;
}

function json(data) {
    return {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data)};
}

async function hash(bytes) {
    const digest = await crypto.subtle.digest('SHA-256', bytes);
    return Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('');
}

function showProgress(done, total) {
    // Leave 100% for the server's final SHA-256 and HOLD confirmation.
    progress.value = Math.min(99, Math.floor(100 * done / total));
    percent.value = progress.value + '%';
}

async function loadActive(announce = true) {
    active = await api('/uploads/active');
    cancel.hidden = !active.id;
    if (announce && active.id) {
        status.textContent = 'Є незавершене завантаження. Виберіть ті самі фото в тому самому порядку й натисніть «Завантажити фото».';
    }
}

function drawPreviews() {
    urls.forEach(url => URL.revokeObjectURL(url));
    urls = [];
    previews.replaceChildren();
    for (const [index, file] of Array.from(filesInput.files).slice(0, 24).entries()) {
        const button = document.createElement('button');
        button.type = 'button';
        button.setAttribute('aria-pressed', String(main === index + 1));
        const picture = document.createElement('img');
        picture.alt = 'Фото ' + (index + 1);
        const url = URL.createObjectURL(file);
        urls.push(url);
        picture.src = url;
        const label = document.createElement('span');
        label.textContent = '№' + (index + 1) + (main === index + 1 ? ' · головне' : '');
        button.append(picture, label);
        button.onclick = () => {
            if (start.disabled) return;
            main = index + 1;
            drawPreviews();
        };
        previews.append(button);
    }
}
filesInput.addEventListener('change', () => { main = 1; drawPreviews(); });

function busy(value) {
    filesInput.disabled = start.disabled = cancel.disabled = value;
}
function message(error) {
    return error instanceof TypeError
        ? 'Зв’язок перервано. Після відновлення натисніть «Завантажити фото». Збережені частини буде пропущено.'
        : error.message;
}

start.addEventListener('click', async () => {
    const files = Array.from(filesInput.files);
    if (!files.length || files.length > 24 || files.some(file => !file.size || file.size > limit)) {
        status.textContent = 'Виберіть від 1 до 24 фото, кожне до 10 МіБ.';
        return;
    }
    busy(true);
    try {
        status.textContent = 'Обчислюю контрольні суми оригіналів…';
        const metadata = [];
        for (const file of files) metadata.push({size: file.size, sha256: await hash(await file.arrayBuffer())});
        const total = metadata.reduce((sum, file) => sum + file.size, 0);
        await loadActive(false);
        const id = active.id || sessionStorage.getItem('p107-upload') || crypto.randomUUID().replaceAll('-', '');
        sessionStorage.setItem('p107-upload', id);
        const path = '/uploads/' + id;
        const draft = await api(path + '/begin', json({files: metadata}));
        if (draft.location) {
            sessionStorage.removeItem('p107-upload');
            window.location.assign(draft.location);
            return;
        }
        cancel.hidden = false;
        status.textContent = draft.lot + ' · передаю оригінали…';
        let done = 0;
        for (const [index, file] of files.entries()) {
            for (let offset = 0, part = 0; offset < file.size; offset += active.chunk, part++) {
                const chunk = file.slice(offset, offset + active.chunk);
                if (!draft.parts[index].includes(part)) {
                    const bytes = await chunk.arrayBuffer();
                    await api(path + '/' + index + '/' + part, {
                        method: 'POST', body: bytes,
                        headers: {'Content-Type': 'application/octet-stream', 'X-Part-SHA256': await hash(bytes)},
                    });
                }
                done += chunk.size;
                showProgress(done, total);
            }
        }
        status.textContent = draft.lot + ' · перевіряю цілісність і зберігаю HOLD…';
        const result = await api(path + '/finish', json({main_photo: main}));
        progress.value = 100;
        percent.value = '100%';
        sessionStorage.removeItem('p107-upload');
        window.location.assign(result.location);
    } catch (error) {
        status.textContent = message(error);
    } finally {
        busy(false);
    }
});
cancel.addEventListener('click', async () => {
    if (!window.confirm('Скасувати незавершене завантаження?')) return;
    busy(true);
    try {
        await loadActive(false);
        if (active.id) await api('/uploads/' + active.id + '/cancel', json({}));
        sessionStorage.removeItem('p107-upload');
        cancel.hidden = true;
        showProgress(0, 1);
        status.textContent = 'Чернетку скасовано. Можна вибрати інші фото.';
    } catch (error) {
        status.textContent = message(error);
    } finally {
        busy(false);
    }
});
loadActive().catch(error => { status.textContent = message(error); });
