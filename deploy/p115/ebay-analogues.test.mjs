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

const scenarios = [
    {
        name:'militaria archive',
        text:['Pair of naval shoulder boards black stripes',
              'Shoulder boards patterned gold textile insignia', 'Naval shoulder boards gold buttons'],
        image:['Pair of naval shoulder boards with anchor buttons',
               'Single naval shoulder board with anchor button', 'Pair of shoulder boards with stars'],
        context:{facts:['anchor buttons','black stripes','gold patterned textile'], quantity:2},
        conflict:1,
    },
    {
        name:'photo equipment',
        text:['Canon AE-1 film camera body black', 'Canon AE-1 film camera with lens kit',
              'Canon AE-1 film camera silver body'],
        image:['Canon AE-1 film camera chrome top body', 'Lot of 3 Canon AE-1 film camera bodies',
               'Canon AE-1 film camera 35mm chrome body'],
        context:{facts:['chrome top','35mm','camera body'], quantity:1, aspects:{material:'metal'}},
        conflict:1,
    },
    {
        name:'tableware',
        text:['Set of 4 transferware dinner plates blue border',
              'Blue transferware dinner plates floral motif', 'Transferware dinner plates ceramic',
              'Transferware blue floral dinner plates'],
        image:['Set of 4 dinner plates floral blue transferware',
               'Set of 6 dinner plates blue transferware', 'Blue transferware dinner plates makers mark'],
        context:{facts:['floral motif','blue border','ceramic'], quantity:4, aspects:{material:'ceramic'}},
        conflict:1,
    },
];

for (const scenario of scenarios) {
    test('balances detailed review for ' + scenario.name, async () => {
        const offers = (titles, prefix) => titles.map((title, index)=>({
            ...listing(prefix + String(index)), title,
        }));
        const text = offers(scenario.text, '12345000');
        const image = offers(scenario.image, '12346000');
        const requested = [];
        const results = await researchAnalogues(text, image, async path => {
            const itemId = decodeURIComponent(path.split('/').at(-1));
            requested.push(itemId);
            return {itemId, localizedAspects:[{name:'Material',value:'plastic'}]};
        }, scenario.context);
        assert.equal(requested.length, 3);
        assert.ok(results.slice(0,3).some(row=>row.channels.includes('image')));
        assert.ok(results.slice(0,3).some(row=>row.channels.includes('text')));
        assert.equal(results.find(row=>row.url === image[scenario.conflict].url).quantity_match, 'CONFLICT');
        assert.ok(!requested.includes('v1|' + image[scenario.conflict].url.split('/').at(-1) + '|0'));
        if (scenario.context.aspects) assert.deepEqual(results[0].conflicts, ['Material']);
    });
}

test('reserves an image candidate even when three text candidates otherwise outrank it', async () => {
    const text = ['123450001', '123450002', '123450003'].map(id=>({
        ...listing(id), title:'Floral ceramic porcelain plate', provider_rank:0,
    }));
    const image = {...listing('123460001'), title:'Dinner plate', provider_rank:7};
    const results = await researchAnalogues(text, [image], async path=>({
        itemId:decodeURIComponent(path.split('/').at(-1)), localizedAspects:[],
    }), {facts:['floral','ceramic','porcelain']});
    assert.ok(results.slice(0,3).some(row=>row.url === image.url && row.specifics));
});
