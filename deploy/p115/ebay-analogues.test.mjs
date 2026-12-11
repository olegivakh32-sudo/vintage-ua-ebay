import test from 'node:test';
import assert from 'node:assert/strict';
import { researchAnalogues } from './ebay-analogues.mjs';

const listing = (id, matched_features = []) => ({
    url: 'https://www.ebay.com/itm/' + id,
    title: 'Comparable product',
    currency: 'USD',
    price: '25.00',
    matched_features,
});

test('researches image-only and text-only candidates when the searches have zero overlap', async () => {
    const text = listing('123456789');
    const image = listing('123456780', ['Observed motif']);
    const requested = [];
    const results = await researchAnalogues([text], [image], async path => {
        const id = decodeURIComponent(path.split('/').at(-1));
        requested.push(id);
        return {itemId:id, localizedAspects:[{name:'Material',value:'Wool'}]};
    });
    assert.deepEqual(requested, ['v1|123456780|0', 'v1|123456789|0']);
    assert.deepEqual(results.map(row=>row.channels), [['image'], ['text']]);
    assert.equal(results[0].specifics[0].value, 'Wool');
});

test('deduplicates listings across both channels', async () => {
    const offer = listing('123456789');
    const results = await researchAnalogues([offer], [offer], async () => ({}));
    assert.equal(results.length, 1);
    assert.deepEqual(results[0].channels, ['text', 'image']);
});
