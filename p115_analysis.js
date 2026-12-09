(() => {
    const card = document.querySelector('#commercial-card');
    const status = card?.querySelector('#queue-status');
    const progress = card?.querySelector('#queue-progress');
    const form = card?.querySelector('#analysis-submit');
    if (!status || !form || !progress) return;
    const thumbnails = [];
    let activeThumbnails = 0;
    function loadThumbnails() {
        while (activeThumbnails < 3 && thumbnails.length) {
            const image = thumbnails.shift();
            activeThumbnails++;
            const settled = () => {
                activeThumbnails--;
                loadThumbnails();
            };
            image.addEventListener('load', settled, {once: true});
            image.addEventListener('error', settled, {once: true});
            image.src = image.dataset.thumbSrc;
        }
    }
    const images = document.querySelectorAll('[data-thumb-src]');
    if ('IntersectionObserver' in window) {
        const observer = new IntersectionObserver(entries => {
            for (const entry of entries) {
                if (!entry.isIntersecting) continue;
                observer.unobserve(entry.target);
                thumbnails.push(entry.target);
            }
            loadThumbnails();
        }, {rootMargin: '160px'});
        images.forEach(image => observer.observe(image));
    } else {
        thumbnails.push(...images);
        loadThumbnails();
    }
    let timer;
    let delay = 2500;
    const running = new Set(['QUEUED', 'PREPARING', 'IN_FLIGHT', 'RESULT_READY']);

    const schedule = () => {
        clearTimeout(timer);
        timer = setTimeout(poll, delay);
    };

    async function poll() {
        if (document.hidden) return schedule();
        try {
            const response = await fetch(card.dataset.statusUrl, {
                credentials: 'same-origin', redirect: 'error', headers: {'Accept': 'application/json'}
            });
            if (response.status === 401) {
                status.textContent = 'Сесія завершилася. Увійдіть знову, щоб переглянути результат.';
                return;
            }
            if (!response.ok) throw new Error();
            const state = await response.json();
            status.textContent = state.label;
            status.dataset.status = state.status;
            if (state.status === 'IMPORTED') {
                const page = await fetch(window.location.href, {credentials: 'same-origin', redirect: 'error'});
                if (!page.ok) throw new Error();
                const parsed = new DOMParser().parseFromString(await page.text(), 'text/html');
                const latest = parsed.querySelector('#commercial-card');
                if (!latest) throw new Error();
                // Leave the live form and any unsaved owner edits intact.
                const updated = latest.querySelectorAll('[data-analysis-result]');
                card.querySelectorAll('[data-analysis-result]').forEach((fields, index) => {
                    if (updated[index]) fields.replaceChildren(...updated[index].childNodes);
                });
                progress.value = 3;
                return;
            }
            if (state.status === 'QUEUED') progress.value = 1;
            else if (running.has(state.status)) progress.removeAttribute('value');
            else {
                progress.value = 0;
                return;
            }
            delay = Math.min(delay + 1500, 12000);
        } catch {
            status.textContent = 'Сервер тимчасово недоступний. Перевіримо статус знову.';
            delay = Math.min(delay * 2, 30000);
        }
        schedule();
    }

    form.addEventListener('submit', async event => {
        event.preventDefault();
        const button = form.querySelector('button');
        button.disabled = true;
        clearTimeout(timer);
        try {
            const response = await fetch(form.action, {
                method: 'POST', body: new FormData(form), credentials: 'same-origin', redirect: 'error',
                headers: {'Accept': 'application/json'}
            });
            if (!response.ok) throw new Error();
            const state = await response.json();
            status.textContent = state.label;
            delay = 2500;
            schedule();
        } catch {
            status.textContent = 'Запуск не підтверджено. Можна перевірити чергу або натиснути ще раз.';
            schedule();
        } finally {
            button.disabled = false;
        }
    });

    if (running.has(status.dataset.status)) schedule();
})();
