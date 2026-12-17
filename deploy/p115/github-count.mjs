import { createHash } from 'node:crypto';
import { spawnSync } from 'node:child_process';
import { researchAnalogues } from './ebay-analogues.mjs';

const job = process.env.LOTNEXO_JOB;
const secret = process.env.P094_PILOT_OPENAI_API_KEY;
const root = `https://lotnexo-p115-acceptance.onrender.com/bridge/p115-count/${job}`;
let phase = 'setup';

async function step(name, operation) {
    phase = name;
    const started = performance.now();
    try {
        const value = await operation();
        const elapsed = Math.round(performance.now() - started);
        console.log(`phase=${name} status=ok elapsed_ms=${elapsed}`);
        return [value, elapsed];
    } catch (error) {
        const reason = ['TimeoutError', 'AbortError'].includes(error?.name) ? 'timeout'
            : Number.isInteger(error?.status) ? `HTTP_${error.status}` : 'failed';
        console.error(`phase=${name} status=${reason} elapsed_ms=${Math.round(performance.now()-started)}`);
        throw error;
    }
}

async function request(url, headers, options = {}, timeoutMs = 45000) {
    const response = await fetch(url, {
        headers, redirect: 'error', signal: AbortSignal.timeout(timeoutMs), ...options,
    });
    if (!response.ok) {
        const error = new Error();
        error.status = response.status;
        throw error;
    }
    return response;
}

async function oidc() {
    const url = new URL(process.env.ACTIONS_ID_TOKEN_REQUEST_URL);
    if (url.protocol !== 'https:' || !url.hostname.endsWith('.actions.githubusercontent.com')) throw new Error();
    url.searchParams.set('audience', 'lotnexo-p115-count');
    const response = await request(url, {Authorization: `Bearer ${process.env.ACTIONS_ID_TOKEN_REQUEST_TOKEN}`});
    return (await response.json()).value;
}

function callback(operation, token, data) {
    return request(root + '/' + operation, {Authorization: `Bearer ${token}`, 'Content-Type':'application/json'},
        {method:'POST', body: data === undefined ? undefined : JSON.stringify(data)});
}

let token;
let countMode = false;
let transportMode = 'unknown';
const ebayBase = 'https://api.ebay.com';
async function readBrowse(get, query, categoryId, facts = [], requiredQuery = query) {
    if (typeof query !== 'string' || !query.trim() || query.length > 160)
        return {status:'NO_VERIFIED_QUERY', offers:[]};
    const tokens = requiredQuery.toLowerCase().match(/[a-z0-9]+/g) || [];
    if (!tokens.length) return {status:'NO_VERIFIED_QUERY', offers:[]};
    try {
        const params = {q:query, limit:'12'};
        if (categoryId) params.category_ids = categoryId;
        const data = await get('/buy/browse/v1/item_summary/search', params);
        const offers = [];
        const seen = new Set();
        for (const [provider_rank, row] of (Array.isArray(data.itemSummaries) ? data.itemSummaries : []).slice(0,12).entries()) {
            const item = /^v1\|(\d{9,15})\|0$/.exec(row.itemId || '')?.[1];
            const title = typeof row.title === 'string' ? row.title.slice(0,160) : '';
            const words = new Set(title.toLowerCase().match(/[a-z0-9]+/g) || []);
            const price = row.price?.value;
            if (!item || seen.has(item) || !tokens.every(word => words.has(word))
                    || (categoryId && !row.categories?.some(category => category.categoryId === categoryId))
                    || !/^[0-9]{1,8}(?:\.[0-9]{1,2})?$/.test(price || '')
                    || Number(price) <= 0 || row.price?.currency !== 'USD') continue;
            seen.add(item);
            const matchedFeatures = facts.filter(fact => {
                const feature = fact.toLowerCase().match(/[a-z0-9]+/g) || [];
                return feature.length > 0 && feature.every(word => words.has(word));
            });
            offers.push({url:'https://www.ebay.com/itm/' + item, title, price, currency:'USD',
                matched_features:matchedFeatures, provider_rank});
        }
        return {status:offers.length ? 'ACTIVE_LEADS' : 'NO_MATCHES',
            offers:offers.sort((a,b)=>b.matched_features.length-a.matched_features.length)};
    } catch (error) {
        return {status:Number.isInteger(error?.status) ? 'HTTP_' + error.status : 'UNAVAILABLE', offers:[]};
    }
}

async function readEbay(payload) {
    const client = process.env.VINTAGE_EBAY_TAXONOMY_CLIENT_ID;
    const pass = process.env.VINTAGE_EBAY_TAXONOMY_CLIENT_SECRET;
    if (!client || !pass || payload.kind !== 'EBAY_READ') throw new Error();
    const auth = await request(ebayBase + '/identity/v1/oauth2/token',
        {Authorization:'Basic ' + Buffer.from(client + ':' + pass).toString('base64'),
         'Content-Type':'application/x-www-form-urlencoded'},
        {method:'POST',body:new URLSearchParams({grant_type:'client_credentials',scope:ebayBase+'/oauth/api_scope'})}, 15000);
    const access = (await auth.json()).access_token;
    if (!access) throw new Error();
    const get = async (path, params) => {
        const url = new URL(ebayBase + path);
        url.search = new URLSearchParams(params);
        const result = await request(url, {Authorization:'Bearer ' + access, 'X-EBAY-C-MARKETPLACE-ID':'EBAY_US'}, {}, 15000);
        const body = await result.text();
        if (Buffer.byteLength(body) > 245000) throw new Error();
        return JSON.parse(body);
    };
    async function market(categoryId) {
        const facts = (payload.visual_facts || []).slice(0,8);
        const context = {facts:payload.category_facts || [], ...payload.analogue_context};
        const base = payload.market_query;
        const refined = payload.refined_query || base;
        let browse = await readBrowse(get, refined, categoryId, facts, base);
        if (refined !== base && (browse.status === 'NO_MATCHES' || browse.status === 'NO_VERIFIED_QUERY'))
            browse = await readBrowse(get, base, categoryId, facts);
        if (categoryId && browse.status === 'NO_MATCHES')
            browse = await readBrowse(get, base, null, facts);
        if (!payload.search_image) return {browse, analogues:await researchAnalogues(browse.offers, [], get, context)};
        const image = payload.search_image;
        if (typeof image !== 'string' || image.length > 700000 || !/^[A-Za-z0-9+/]+={0,2}$/.test(image))
            return {browse,image_browse:{status:'INVALID_IMAGE',offers:[]}};
        const imageGet = async (_path, params) => {
            const url = new URL(ebayBase + '/buy/browse/v1/item_summary/search_by_image');
            url.searchParams.set('limit', params.limit);
            if (params.category_ids) url.searchParams.set('category_ids', params.category_ids);
            const reply = await request(url, {Authorization:'Bearer ' + access,
                'X-EBAY-C-MARKETPLACE-ID':'EBAY_US','Content-Type':'application/json'},
                {method:'POST',body:JSON.stringify({image})}, 15000);
            const body = await reply.text();
            if (Buffer.byteLength(body) > 245000) throw new Error();
            return JSON.parse(body);
        };
        const image_browse = await readBrowse(imageGet, payload.market_query, categoryId, facts);
        const analogues = await researchAnalogues(browse.offers, image_browse.offers, get, context);
        return {browse,image_browse,analogues};
    }
    try {
        const prefix = '/commerce/taxonomy/v1';
        const tree = await get(prefix + '/get_default_category_tree_id', {marketplace_id:'EBAY_US'});
        if (!/^\d+$/.test(tree.categoryTreeId) || !tree.categoryTreeVersion) throw new Error();
        const root = prefix + '/category_tree/' + tree.categoryTreeId;
        async function readLeaf(id) {
            if (!/^[1-9][0-9]{0,11}$/.test(id)) throw new Error();
            const subtree = await get(root + '/get_category_subtree',{category_id:id});
            const leaf = subtree.categorySubtreeNode;
            if (leaf?.leafCategoryTreeNode !== true || String(leaf.category.categoryId)!==id
                || String(subtree.categoryTreeVersion)!==String(tree.categoryTreeVersion)
                || String(subtree.categoryTreeId)!==String(tree.categoryTreeId)) throw new Error();
            const aspects=(await get(root+'/get_item_aspects_for_category',{category_id:id})).aspects;
            const policies=(await get('/sell/metadata/v1/marketplace/EBAY_US/get_item_condition_policies',
                {filter:'categoryIds:{'+id+'}'})).itemConditionPolicies;
            const policy = policies.find(entry=>String(entry.categoryId)===id);
            if (!Array.isArray(aspects) || typeof policy?.itemConditionRequired !== 'boolean') throw new Error();
            return {id,name:leaf.category.categoryName,tree_id:String(tree.categoryTreeId),
                tree_version:String(tree.categoryTreeVersion),aspects,condition_policy:policy};
        }
        let id = payload.category_id;
        let candidates = [];
        if (!id) {
            if (typeof payload.identity !== 'string' || payload.identity.length > 80) throw new Error();
            const categoryPath = root + '/get_category_suggestions';
            const categoryQuery = payload.category_query || payload.identity;
            let suggested = await get(categoryPath, {q:categoryQuery});
            if (!suggested.categorySuggestions?.length && categoryQuery !== payload.identity)
                suggested = await get(categoryPath, {q:payload.identity});
            candidates = (suggested.categorySuggestions || []).slice(0,5)
                .map(row=>({id:String(row.category.categoryId),name:row.category.categoryName,
                    ancestors:(row.categoryTreeNodeAncestors || []).map(node=>node.categoryName)
                        .filter(name=>typeof name === 'string').slice(0,20)}));
            const selection = spawnSync('python3', ['-c',
                'import json,sys; from catalog_policy import p115_category_candidate; d=json.load(sys.stdin); print(p115_category_candidate(d["identity"], d["candidates"], d["facts"]) or "")'],
                {input:JSON.stringify({identity:payload.identity,candidates,facts:payload.category_facts || []}), encoding:'utf8', timeout:5000,
                    env:{PATH:process.env.PATH}});
            if (selection.status !== 0) throw new Error();
            id = selection.stdout.trim();
            if (!id) {
                const ids = [...new Set(candidates.map(candidate => candidate.id))].slice(0,2);
                const [marketEvidence, leaves] = await Promise.all([
                    market(), Promise.allSettled(ids.map(readLeaf))
                ]);
                const candidate_metadata = leaves.flatMap(leaf => leaf.status === 'fulfilled' ? [leaf.value] : []);
                return {candidates, ...marketEvidence, candidate_metadata};
            }
        }
        const [metadata, marketEvidence] = await Promise.all([readLeaf(id), market(id)]);
        return {candidates, ...marketEvidence, metadata};
    } catch (error) {
        return {candidates:[], category_status:Number.isInteger(error?.status) ? 'HTTP_' + error.status : 'UNAVAILABLE',
            ...await market()};
    }
}

try {
    if (!/^[a-f0-9]{32}$/.test(job ?? '')) throw new Error();
    [token] = await step('oidc', oidc);
    const [claim, claimMs] = await step('claim_transfer', async () => {
        const response = await callback('claim', token);
        countMode = ['count','ebay'].includes(response.headers.get('x-lotnexo-mode'));
        const bytes = Buffer.from(await response.arrayBuffer());
        const hash = createHash('sha256').update(bytes).digest('hex');
        if (hash !== response.headers.get('x-lotnexo-payload-sha256')) throw new Error();
        return {payload: JSON.parse(bytes.toString('ascii')), hash, mode: response.headers.get('x-lotnexo-mode')};
    });
    const {payload, hash, mode} = claim;
    transportMode = mode;
    if (mode === 'ebay') {
        const [result] = await step('ebay_read_only', () => readEbay(payload));
        await step('ebay_receipt', () => callback('ebay-finish', token, {payload_sha256: hash, metadata: result}));
    } else {
        if (!secret || payload.model !== 'gpt-6.1-terra' || 'tools' in payload) throw new Error();
        if (mode === 'paid') {
            if (payload.service_tier !== 'default' || payload.store !== false || payload.max_output_tokens !== 2400
                || payload.truncation !== 'disabled') throw new Error();
            const [result] = await step('provider_paid_once', async () => {
                const response = await request('https://api.openai.com/v1/responses',
                    {Authorization: 'Bearer ' + secret, 'Content-Type': 'application/json',
                        'X-Client-Request-Id': 'lotnexo-p115-' + job},
                    {method:'POST', body:JSON.stringify(payload)}, 180000);
                const id = response.headers.get('x-request-id');
                const checkpoint = id && /^[A-Za-z0-9_-]{1,128}$/.test(id)
                    ? callback('paid-checkpoint', token, {request_id:id}).catch(() => null) : null;
                const result = await response.json();
                await checkpoint;
                return result;
            });
            await step('paid_receipt', async () => {
                for (let attempt = 0; attempt < 3; attempt++) {
                    try {
                        return await callback('paid-finish', await oidc(), result);
                    } catch (error) {
                        if (attempt === 2 || [400, 403, 409].includes(error.status)) throw error;
                    }
                }
            });
        } else {
            if (mode !== 'count') throw new Error();
            const fields = ['model', 'input', 'reasoning', 'text', 'truncation'];
            const wire = Object.fromEntries(fields.filter(key => key in payload).map(key => [key, payload[key]]));
            await step('progress', () => callback('progress', token, {elapsed_ms: claimMs}));
            const [result, countMs] = await step('provider_count', async () => {
                const response = await request('https://api.openai.com/v1/responses/input_tokens',
                    {Authorization: `Bearer ${secret}`, 'Content-Type': 'application/json'},
                    {method:'POST', body:JSON.stringify(wire)});
                return response.json();
            });
            if (!Number.isSafeInteger(result.input_tokens) || result.input_tokens <= 0) throw new Error();
            await step('receipt', () => callback('finish', token,
                {payload_sha256: hash, tokens: result.input_tokens, elapsed_ms: countMs}));
        }
    }
} catch {
    const failure = phase;
    if (countMode && token) {
        try { await step('reject', () => callback('reject', token)); } catch {}
    }
    console.error(`LOTNEXO managed transport did not complete. mode=${transportMode} phase=${failure}`);
    if (transportMode === 'paid' && failure === 'provider_paid_once') {
        console.error('Paid request outcome is unknown. Reconcile provider billing and request ID; do not retry automatically.');
    }
    process.exitCode = 1;
}
