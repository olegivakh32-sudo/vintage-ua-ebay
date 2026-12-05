import { createRemoteJWKSet, jwtVerify } from "npm:jose@6.2.3";

const issuer = "https://token.actions.githubusercontent.com";
const audience = "lotnexo-transport";
const repositoryOwner = "olegivakh32-sudo";
const repositoryName = "vintage-ua-ebay";
const repositoryOwnerId = "326086844";
const repositoryId = "1360288723";
const repository = repositoryOwner + "/" + repositoryName;
// GitHub enables immutable subjects for this repository. workflow_ref still uses names.
const subjectPrefix = `repo:${repositoryOwner}@${repositoryOwnerId}/${repositoryName}@${repositoryId}`;
const environment = "p094-vision-pilot";
const workflow = ".github/workflows/lotnexo-managed-transport.yml";
const jwks = createRemoteJWKSet(new URL(issuer + "/.well-known/jwks"));
const project = Deno.env.get("SUPABASE_URL");
const serviceKey = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
const allowedRef = "refs/tags/p095-lotnexo-managed-transport";
const analysisRevisions = new Map([
  ["refs/tags/lotnexo-analysis-stable-v1", "a7214462f7ec74107f69cb4aa7e34c995f81abb3"],
  ["refs/tags/p096-lot004-managed-approved", "7e9d8ce34c4fd48ccd16e3e965c8268f5dd997f5"],
  ["refs/tags/p096-lot004-managed-approved-r2", "47d1b6f16b2daabfa4a6402c032a779c8b55aacf"],
]);
const signedAnalysisRef = "refs/tags/lotnexo-analysis-stable-v1";
const signedAnalysisWorkflow = ".github/workflows/lotnexo-signed-analysis.yml";
const analysisWorkflow = ".github/workflows/lotnexo-managed-analysis.yml";

function reply(status: number, value: unknown) {
  return Response.json(value, {
    status,
    headers: { "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff" },
  });
}

async function sweepExpired(project: string, serviceKey: string) {
  const auth = { apikey: serviceKey, Authorization: "Bearer " + serviceKey,
    "Content-Type": "application/json" };
  const registryHeaders = { ...auth, "Accept-Profile": "lotnexo_transport",
    "Content-Profile": "lotnexo_transport" };
  const now = new Date().toISOString();
  const rows = new URL(project + "/rest/v1/lotnexo_transport_jobs");
  rows.searchParams.set("select", "id,storage_scope,input_parts,output_parts");
  rows.searchParams.set("cleaned_at", "is.null");
  rows.searchParams.set("cleanup_after", "lt." + now);
  rows.searchParams.set("order", "cleanup_after,id");
  rows.searchParams.set("limit", "8");
  const result = await fetch(rows, { headers: registryHeaders, redirect: "error", signal: AbortSignal.timeout(5000) });
  if (!result.ok) throw Error("registry");
  let cleaned = 0;
  for (const row of await result.json()) {
    if (!/^[a-f0-9]{24}$/.test(row.storage_scope) ||
        !/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(row.id) ||
        !Number.isInteger(row.input_parts) || row.input_parts < 1 || row.input_parts > 50 ||
        !Number.isInteger(row.output_parts) || row.output_parts < 1 || row.output_parts > 14) {
      throw Error("scope");
    }
    const prefix = "lot004/" + row.storage_scope;
    const names = [
      ...Array.from({length: row.input_parts}, (_, i) => "in-" + String(i).padStart(2, "0")),
      ...Array.from({length: row.output_parts}, (_, i) => "out-" + String(i).padStart(2, "0")),
      "probe", "receipt",
    ];
    const removed = await fetch(project + "/storage/v1/object/lotnexo-transfer", {
      method: "DELETE", headers: auth, redirect: "error", signal: AbortSignal.timeout(7000),
      body: JSON.stringify({ prefixes: names.map(name => prefix + "/" + name) }),
    });
    if (!removed.ok) throw Error("storage");
    await removed.body?.cancel();
    const listed = await fetch(project + "/storage/v1/object/list/lotnexo-transfer", {
      method: "POST", headers: auth, redirect: "error", signal: AbortSignal.timeout(5000),
      body: JSON.stringify({ prefix, limit: 1 }),
    });
    if (!listed.ok || (await listed.json()).length !== 0) throw Error("scope_not_empty");
    const update = await fetch(project + "/rest/v1/lotnexo_transport_jobs?id=eq." + row.id, {
      method: "PATCH", headers: registryHeaders, redirect: "error", signal: AbortSignal.timeout(5000),
      body: JSON.stringify({ payload: null, cleaned_at: now }),
    });
    if (!update.ok) throw Error("registry");
    cleaned += 1;
  }
  return cleaned;
}

Deno.serve(async (request) => {
  if (request.method !== "POST") return reply(405, { error: "method" });
  if (!project || !serviceKey || !allowedRef) return reply(503, { error: "configuration" });
  const token = request.headers.get("Authorization")?.match(/^Bearer ([\w.-]+)$/)?.[1];
  if (!token) return reply(401, { error: "authentication" });
  let claims;
  try {
    ({ payload: claims } = await jwtVerify(token, jwks, {
      issuer, audience, algorithms: ["RS256"], maxTokenAge: "5 minutes",
      requiredClaims: ["exp", "iat", "sub"],
    }));
  } catch {
    return reply(401, { error: "authentication" });
  }

  const requestPath = new URL(request.url).pathname;
  const workflowPath = repository + "/" + workflow + "@";
  if (claims.repository_id !== repositoryId || claims.repository_owner_id !== repositoryOwnerId ||
      claims.runner_environment !== "github-hosted" || claims.run_attempt !== "1" ||
      typeof claims.run_id !== "string" || !/^\d{1,20}$/.test(claims.run_id) ||
      typeof claims.sha !== "string" || !/^[a-f0-9]{40}$/.test(claims.sha) ||
      claims.workflow_sha !== claims.sha) {
    return reply(403, { error: "workflow_identity" });
  }
  if (requestPath.endsWith("/cleanup")) {
    if (claims.sub !== subjectPrefix + ":ref:refs/heads/main" ||
        claims.ref !== "refs/heads/main" || claims.workflow_ref !== workflowPath + "refs/heads/main" ||
        claims.event_name !== "schedule") {
      return reply(403, { error: "cleanup_identity" });
    }
    try {
      return reply(200, { cleaned: await sweepExpired(project, serviceKey) });
    } catch {
      return reply(503, { error: "cleanup" });
    }
  }
  const analysis = requestPath.endsWith("/analysis");
  const requestedRef = analysis ? claims.ref : allowedRef;
  const analysisPath = requestedRef === signedAnalysisRef ? signedAnalysisWorkflow : analysisWorkflow;
  const requestedWorkflow = analysis ? repository + "/" + analysisPath + "@" : workflowPath;
  if (claims.sub !== subjectPrefix + ":environment:" + environment ||
      claims.environment !== environment || claims.ref !== requestedRef ||
      (analysis && (typeof requestedRef !== "string" || claims.sha !== analysisRevisions.get(requestedRef))) ||
      claims.workflow_ref !== requestedWorkflow + requestedRef || claims.event_name !== "workflow_dispatch") {
    return reply(403, { error: "workflow_identity" });
  }

  // The UUID is a locator. The verified workflow identity authorizes the claim.
  const job = request.headers.get("x-lotnexo-job");
  if (!job || !/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(job)) {
    return reply(400, { error: "job_id" });
  }
  try {
    const response = await fetch(project + "/rest/v1/rpc/lotnexo_claim_transport_job", {
      method: "POST",
      headers: {
        apikey: serviceKey,
        Authorization: "Bearer " + serviceKey,
        "Content-Type": "application/json",
        "Content-Profile": "lotnexo_transport",
      },
      redirect: "error",
      signal: AbortSignal.timeout(10000),
      body: JSON.stringify({ job, commit_sha: claims.sha, github_run: claims.run_id }),
    });
    if (!response.ok) return reply(503, { error: "registry" });
    const manifest = await response.json();
    if (!manifest) return reply(404, { error: "job_unavailable" });
    return reply(200, manifest);
  } catch {
    return reply(503, { error: "registry" });
  }
});
