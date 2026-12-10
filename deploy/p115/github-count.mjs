import { createHash } from 'node:crypto';

const job = process.env.LOTNEXO_JOB;
const secret = process.env.P094_PILOT_OPENAI_API_KEY;
const origin = 'https://lotnexo-p115-acceptance.onrender.com';
const root = `${origin}/bridge/p115-count/${job}`;

async function json(url, headers, options = {}) {
    const response = await fetch(url, {
        headers, redirect: 'error', signal: AbortSignal.timeout(45000), ...options,
    });
    if (!response.ok) throw new Error();
    return response.json();
}

async function oidc() {
    const url = new URL(process.env.ACTIONS_ID_TOKEN_REQUEST_URL);
    if (url.protocol !== 'https:' || !url.hostname.endsWith('.actions.githubusercontent.com')) throw new Error();
    url.searchParams.set('audience', 'lotnexo-p115-count');
    return (await json(url, {Authorization: `Bearer ${process.env.ACTIONS_ID_TOKEN_REQUEST_TOKEN}`})).value;
}

let claimed = false;
try {
    if (!/^[a-f0-9]{32}$/.test(job ?? '') || !secret) throw new Error();
    const claim = await json(root + '/claim', {Authorization: `Bearer ${await oidc()}`}, {method: 'POST'});
    claimed = true;
    const hash = createHash('sha256').update(claim.payload_json, 'ascii').digest('hex');
    if (hash !== claim.payload_sha256) throw new Error();
    const payload = JSON.parse(claim.payload_json);
    if (payload.model !== 'gpt-6.1-terra' || 'tools' in payload) throw new Error();
    const fields = ['model', 'input', 'reasoning', 'text', 'truncation'];
    const wire = Object.fromEntries(fields.filter(key => key in payload).map(key => [key, payload[key]]));
    const result = await json('https://api.openai.com/v1/responses/input_tokens',
        {Authorization: `Bearer ${secret}`, 'Content-Type': 'application/json'},
        {method: 'POST', body: JSON.stringify(wire)});
    if (!Number.isSafeInteger(result.input_tokens) || result.input_tokens <= 0) throw new Error();
    await json(root + '/finish', {Authorization: `Bearer ${await oidc()}`, 'Content-Type': 'application/json'},
        {method: 'POST', body: JSON.stringify({payload_sha256: hash, tokens: result.input_tokens})});
} catch {
    if (claimed) {
        try {
            await json(root + '/reject', {Authorization: `Bearer ${await oidc()}`}, {method: 'POST'});
        } catch {}
    }
    console.error('LOTNEXO count-only bridge did not complete.');
    process.exitCode = 1;
}
