'use strict';
const filesInput = document.querySelector('#p107-files');
const previews = document.querySelector('#p107-photos');
const status = document.querySelector('#p107-status');
const progress = document.querySelector('#p107-progress');
const percent = document.querySelector('#p107-percent');
const start = document.querySelector('#p107-start');
const cancel = document.querySelector('#p107-cancel');
const maxFrames = Number(filesInput.dataset.limit);
const limit = 10 * 1024 * 1024;
let active;
let main = 1;
let urls = [];
let thumbnails;
let renderGeneration = 0;
let preparedFiles;

async function smallThumbnail(image, file, generation) {
    let bitmap;
    try {
        if (!window.createImageBitmap) throw new Error('thumbnail unavailable');
        bitmap = await createImageBitmap(file, {resizeWidth: 176, resizeQuality: 'low'});
        if (generation !== renderGeneration) return;
        const canvas = document.createElement('canvas');
        const scale = Math.min(1, 176 / Math.max(bitmap.width, bitmap.height));
        canvas.width = Math.max(1, Math.round(bitmap.width * scale));
        canvas.height = Math.max(1, Math.round(bitmap.height * scale));
        canvas.getContext('2d').drawImage(bitmap, 0, 0, canvas.width, canvas.height);
        const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/jpeg', 0.75));
        if (generation !== renderGeneration) return;
        if (!blob) throw new Error('thumbnail unavailable');
        const url = URL.createObjectURL(blob);
        urls.push(url);
        image.src = url;
    } catch {
        if (generation !== renderGeneration) return;
        const url = URL.createObjectURL(file);
        urls.push(url);
        image.src = url;
    } finally {
        bitmap?.close();
    }
}

async function api(path, options) {
    const headers = new Headers(options?.headers);
    const csrf = document.querySelector('meta[name="csrf-token"]')?.content;
    if (csrf && options?.method === 'POST') headers.set('X-CSRF-Token', csrf);
    const response = await fetch(path, {...options, headers, credentials: 'same-origin', redirect: 'error'});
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
    thumbnails?.disconnect();
    const generation = ++renderGeneration;
    const pending = new Map();
    let queue = Promise.resolve();
    thumbnails = new IntersectionObserver(entries => {
        for (const entry of entries) {
            if (!entry.isIntersecting) continue;
            const image = entry.target;
            const file = pending.get(image);
            thumbnails.unobserve(image);
            pending.delete(image);
            if (file) queue = queue.then(() => generation === renderGeneration &&
                smallThumbnail(image, file, generation));
        }
    }, {rootMargin: '120px'});
    for (const [index, file] of Array.from(filesInput.files).slice(0, maxFrames).entries()) {
        const button = document.createElement('button');
        button.type = 'button';
        button.setAttribute('aria-pressed', String(main === index + 1));
        const picture = document.createElement('img');
        picture.alt = 'Фото ' + (index + 1);
        picture.loading = 'lazy';
        picture.decoding = 'async';
        pending.set(picture, file);
        thumbnails.observe(picture);
        const label = document.createElement('span');
        label.textContent = '№' + (index + 1) + (main === index + 1 ? ' · головне' : '');
        button.append(picture, label);
        button.onclick = () => {
            if (start.disabled) return;
            main = index + 1;
            if (active?.id === sessionStorage.getItem('p107-upload')) {
                sessionStorage.setItem('p107-main', String(main));
            }
            Array.from(previews.children).forEach((item, i) => {
                item.setAttribute('aria-pressed', String(main === i + 1));
                item.lastChild.textContent = '№' + (i + 1) + (main === i + 1 ? ' · головне' : '');
            });
        };
        previews.append(button);
    }
}
filesInput.addEventListener('change', () => {
    const existing = active?.id && active.id === sessionStorage.getItem('p107-upload');
    const savedMain = existing && Number(sessionStorage.getItem('p107-main'));
    main = savedMain >= 1 && savedMain <= filesInput.files.length ? savedMain : 1;
    preparedFiles = null;
    drawPreviews();
});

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
    if (!files.length || files.length > maxFrames || files.some(file => !file.size || file.size > limit)) {
        status.textContent = 'Виберіть від 1 до ' + maxFrames + ' фото, кожне до 10 МіБ.';
        return;
    }
    busy(true);
    try {
        status.textContent = 'Обчислюю контрольні суми оригіналів…';
        if (!preparedFiles) {
            const metadata = [];
            for (const file of files) {
                const row = {size: file.size, sha256: await hash(await file.arrayBuffer())};
                if (maxFrames > 24) {
                    const name = file.name.replace(/[_.-]/g, ' ').toLowerCase();
                    const clues = [['ruler', /ruler|caliper|лінійк|рулетк/], ['scale', /weigh|scale|ваги/],
                        ['service', /shipping label|tracking label|накладн|службов/],
                        ['markings', /marking|label|nameplate|шильдик|маркуван/], ['defect', /defect|scratch|crack|дефект|подряп|тріщин/]];
                    const hint = clues.find(([, expression]) => expression.test(name));
                    if (hint) row.hint = hint[0];
                }
                metadata.push(row);
            }
            preparedFiles = metadata;
        }
        const metadata = preparedFiles;
        const total = metadata.reduce((sum, file) => sum + file.size, 0);
        await loadActive(false);
        const id = active.id || sessionStorage.getItem('p107-upload') || crypto.randomUUID().replaceAll('-', '');
        sessionStorage.setItem('p107-upload', id);
        sessionStorage.setItem('p107-main', String(main));
        const path = '/uploads/' + id;
        const draft = await api(path + '/begin', json({files: metadata}));
        if (draft.location) {
            sessionStorage.removeItem('p107-upload');
            sessionStorage.removeItem('p107-main');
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
                    const digest = chunk.size === file.size ? metadata[index].sha256 : await hash(await chunk.arrayBuffer());
                    await api(path + '/' + index + '/' + part, {
                        method: 'POST', body: chunk,
                        headers: {'Content-Type': 'application/octet-stream', 'X-Part-SHA256': digest},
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
        sessionStorage.removeItem('p107-main');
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
        sessionStorage.removeItem('p107-main');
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
