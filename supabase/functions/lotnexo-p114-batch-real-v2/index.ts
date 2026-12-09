import { createRemoteJWKSet, jwtVerify } from "npm:jose@6.2.3";

const issuer = "https://token.actions.githubusercontent.com";
const jwks = createRemoteJWKSet(new URL(issuer + "/.well-known/jwks"));
const repository = "olegivakh32-sudo/vintage-ua-ebay";
const repositoryId = "1360288723";
const ownerId = "326086844";
const environment = "p094-vision-pilot";
const ref = "refs/tags/lotnexo-p114-batch-real-v2";
const workflow = repository + "/.github/workflows/lotnexo-p114-batch-real.yml@" + ref;
const subject = "repo:olegivakh32-sudo@326086844/vintage-ua-ebay@1360288723:environment:" + environment;
const job = "ffdd5b6b-8f39-4856-8158-af7ee4f07567";
const archiveHash = "2a081d5e18bcc42e232e5497b194afd67a6d29ec1c653bcb44da5103054c03dd";

const reply = (status: number, data: unknown) =>
  Response.json(data, { status, headers: { "Cache-Control": "private, no-store" } });

Deno.serve(async (request) => {
  const revision = Deno.env.get("LOTNEXO_P114_REAL_V2_SHA");
  const project = Deno.env.get("SUPABASE_URL");
  const key = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
  if (!revision || !/^[a-f0-9]{40}$/.test(revision) || !project || !key) {
    return reply(503, { error: "configuration" });
  }
  const token = request.headers.get("Authorization")?.match(/^Bearer ([\w.-]+)$/)?.[1];
  if (request.method !== "POST" || !token || request.headers.get("x-lotnexo-job") !== job) {
    return reply(401, { error: "authentication" });
  }
  let claims;
  try {
    ({ payload: claims } = await jwtVerify(token, jwks, {
      issuer, audience: "lotnexo-transport", algorithms: ["RS256"], maxTokenAge: "5 minutes",
      requiredClaims: ["exp", "iat", "sub"],
    }));
  } catch {
    return reply(401, { error: "authentication" });
  }
  if (claims.sub !== subject || claims.repository !== repository || claims.repository_id !== repositoryId ||
      claims.repository_owner_id !== ownerId || claims.environment !== environment ||
      claims.ref !== ref || claims.workflow_ref !== workflow || claims.event_name !== "push" ||
      claims.sha !== revision || claims.workflow_sha !== revision ||
      claims.runner_environment !== "github-hosted" || claims.run_attempt !== "1" ||
      typeof claims.run_id !== "string" || !/^\d{1,20}$/.test(claims.run_id)) {
    return reply(403, { error: "workflow_identity" });
  }
  try {
    const response = await fetch(project + "/rest/v1/rpc/lotnexo_claim_transport_job", {
      method: "POST", redirect: "error", signal: AbortSignal.timeout(10000),
      headers: { apikey: key, Authorization: "Bearer " + key, "Content-Type": "application/json",
                 "Content-Profile": "lotnexo_transport" },
      body: JSON.stringify({ job, commit_sha: revision, github_run: claims.run_id }),
    });
    if (!response.ok) return reply(503, { error: "registry" });
    const manifest = await response.json();
    if (!manifest || manifest.sha256 !== archiveHash || manifest.bytes !== 10765441 ||
        manifest.grant?.profile !== "P114_BATCH_REAL_V2") return reply(404, { error: "job_unavailable" });
    return reply(200, manifest);
  } catch {
    return reply(503, { error: "registry" });
  }
});
