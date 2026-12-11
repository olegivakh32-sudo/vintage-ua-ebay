export async function researchAnalogues(text, image, get) {
    const byUrl = new Map();
    for (const [channel, offers] of [['text', text], ['image', image]]) {
        for (const offer of offers) {
            if (!/^https:\/\/www\.ebay\.com\/itm\/[0-9]{9,15}$/.test(offer.url)) continue;
            let match = byUrl.get(offer.url);
            if (!match) {
                match = {...offer, channels:[], matched_features:[]};
                byUrl.set(offer.url, match);
            }
            if (!match.channels.includes(channel)) match.channels.push(channel);
            match.matched_features = [...new Set([...match.matched_features, ...(offer.matched_features || [])])];
        }
    }
    const ranked = [...byUrl.values()].sort((a,b) =>
        b.matched_features.length - a.matched_features.length || b.channels.length - a.channels.length);
    return Promise.all(ranked.slice(0,12).map(async (offer, index) => {
        if (index >= 3) return offer;
        try {
            const itemId = 'v1|' + offer.url.split('/').at(-1) + '|0';
            const item = await get('/buy/browse/v1/item/' + encodeURIComponent(itemId), {});
            if (item.itemId !== itemId) return offer;
            const specifics = (Array.isArray(item.localizedAspects) ? item.localizedAspects : []).slice(0,24)
                .filter(row => typeof row.name === 'string' && typeof row.value === 'string')
                .map(row=>({name:row.name.slice(0,80),value:row.value.slice(0,120)}));
            return {...offer,specifics};
        } catch {
            return offer;
        }
    }));
}
