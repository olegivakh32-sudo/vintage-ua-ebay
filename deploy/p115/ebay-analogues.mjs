const words = value => new Set(value.toLowerCase().match(/[\p{L}\p{N}]+/gu) || []);

function quantityFromTitle(title) {
    const explicit = /\b(?:set|lot|pack) of ([1-9][0-9]?)\b|\b([1-9][0-9]?)\s*(?:pcs|pieces)\b/i.exec(title);
    if (explicit) return Number(explicit[1] || explicit[2]);
    if (/\bpair of\b/i.test(title)) return 2;
    if (/^single\b/i.test(title)) return 1;
    return null;
}

export async function researchAnalogues(text, image, get, context = {}) {
    const byUrl = new Map();
    for (const [channel, offers] of [['text', text], ['image', image]]) {
        for (const [index, offer] of offers.entries()) {
            if (!/^https:\/\/www\.ebay\.com\/itm\/[0-9]{9,15}$/.test(offer.url)) continue;
            let match = byUrl.get(offer.url);
            if (!match) {
                match = {...offer, channels:[], matched_features:[], ranks:{}};
                byUrl.set(offer.url, match);
            }
            if (!match.channels.includes(channel)) match.channels.push(channel);
            match.ranks[channel] ??= offer.provider_rank ?? index;
            match.matched_features = [...new Set([...match.matched_features, ...(offer.matched_features || [])])];
        }
    }
    const facts = [...new Set([...(context.facts || []), ...(context.visual_features || [])])].map(words).filter(tokens=>tokens.size);
    const ranked = [...byUrl.values()].map(offer => {
        const title = words(offer.title);
        const similarity = facts.reduce((sum, tokens) =>
            sum + [...tokens].filter(token=>title.has(token)).length / tokens.size, 0);
        const quantity = quantityFromTitle(offer.title);
        const quantity_match = quantity === null || !context.quantity ? 'UNKNOWN'
            : quantity === context.quantity ? 'MATCH' : 'CONFLICT';
        const providerRank = Math.min(...Object.values(offer.ranks));
        const imageRank = offer.ranks.image;
        const visualSupport = imageRank === undefined ? 0 : (similarity > 0 ? 0.6 : 0.25) / (imageRank + 1);
        const softQuantity = context.quantity_hint && quantity === context.quantity_hint ? 0.35 : 0;
        return {...offer, quantity_match, score:similarity + offer.channels.length * 0.25 + 1 / (providerRank + 1)
            + (quantity_match === 'MATCH' ? 1 : 0) + visualSupport + softQuantity};
    }).sort((a,b)=>b.score-a.score || a.url.localeCompare(b.url));

    const eligible = ranked.filter(row=>row.quantity_match !== 'CONFLICT');
    const selected = new Set();
    for (const channel of ['image', 'text']) {
        const candidate = eligible.find(row=>row.channels.includes(channel) && !selected.has(row.url));
        if (candidate) selected.add(candidate.url);
    }
    for (const offer of eligible) {
        if (selected.size >= 3) break;
        selected.add(offer.url);
    }

    const visible = ranked.filter(offer=>selected.has(offer.url))
        .concat(ranked.filter(offer=>!selected.has(offer.url))).slice(0,12);
    return Promise.all(visible.map(async offer => {
        if (!selected.has(offer.url)) return offer;
        try {
            const itemId = 'v1|' + offer.url.split('/').at(-1) + '|0';
            const item = await get('/buy/browse/v1/item/' + encodeURIComponent(itemId), {});
            if (item.itemId !== itemId) return offer;
            const specifics = (Array.isArray(item.localizedAspects) ? item.localizedAspects : []).slice(0,24)
                .filter(row => typeof row.name === 'string' && typeof row.value === 'string')
                .map(row=>({name:row.name.slice(0,80),value:row.value.slice(0,120)}));
            const conflicts = specifics.filter(row => {
                const expected = context.aspects?.[row.name.toLowerCase()];
                if (!expected) return false;
                const expectedWords = words(expected);
                const reportedWords = words(row.value);
                return expectedWords.size && reportedWords.size &&
                    ![...expectedWords].some(token=>reportedWords.has(token));
            }).map(row=>row.name);
            const sellerId = typeof item.seller?.username === 'string' ? item.seller.username.slice(0,80) : '';
            const condition = typeof item.condition === 'string' ? item.condition.slice(0,80) : '';
            return {...offer,specifics,conflicts,
                ...(sellerId && condition ? {seller_id:sellerId, condition} : {})};
        } catch {
            return offer;
        }
    }));
}
