import { createHash } from 'node:crypto';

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
try {
    if (!/^[a-f0-9]{32}$/.test(job ?? '') || !secret) throw new Error();
    [token] = await step('oidc', oidc);
    const [claim, claimMs] = await step('claim_transfer', async () => {
        const response = await callback('claim', token);
        countMode = response.headers.get('x-lotnexo-mode') === 'count';
        const bytes = Buffer.from(await response.arrayBuffer());
        const hash = createHash('sha256').update(bytes).digest('hex');
        if (hash !== response.headers.get('x-lotnexo-payload-sha256')) throw new Error();
        return {payload: JSON.parse(bytes.toString('ascii')), hash, mode: response.headers.get('x-lotnexo-mode')};
    });
    const {payload, hash, mode} = claim;
    if (payload.model !== 'gpt-6.1-terra' || 'tools' in payload) throw new Error();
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
} catch {
    const failure = phase;
    if (countMode && token) {
        try { await step('reject', () => callback('reject', token)); } catch {}
    }
    console.error(`LOTNEXO count-only bridge did not complete. phase=${failure}`);
    process.exitCode = 1;
}
