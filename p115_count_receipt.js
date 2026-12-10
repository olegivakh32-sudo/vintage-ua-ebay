(() => {
    async function update() {
        const current = document.querySelector('main[data-count-state]');
        if (current?.dataset.countState !== 'COUNT_PENDING') return;
        if (!document.hidden) {
            try {
                const response = await fetch(location.href, {
                    credentials: 'same-origin', redirect: 'error', cache: 'no-store'
                });
                if (response.status === 401) return;
                if (!response.ok) throw new Error();
                const page = new DOMParser().parseFromString(await response.text(), 'text/html');
                const receipt = page.querySelector('main[data-count-state]');
                if (receipt) current.replaceWith(receipt);
            } catch {
                // Keep the current receipt visible until a new status is confirmed.
            }
        }
        setTimeout(update, 5000);
    }
    setTimeout(update, 3000);
})();
