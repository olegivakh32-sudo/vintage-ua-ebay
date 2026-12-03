import { createRemoteJWKSet, jwtVerify } from "npm:jose@6.2.3";

const issuer = "https://token.actions.githubusercontent.com";
const audience = "lotnexo-transport";
const repository = "olegivakh32-sudo/vintage-ua-ebay";
const environment = "p094-vision-pilot";
const workflow = ".github/workflows/lotnexo-managed-transport.yml";
const jwks = createRemoteJWKSet(new URL(issuer + "/.well-known/jwks"));
const project = Deno.env.get("SUPABASE_URL");
const serviceKey = Deno.env.get("SUPABASE_SERVICE_ROLE_KEY");
const allowedRef = Deno.env.get("LOTNEXO_TRANSPORT_REF");

function reply(status: number, value: unknown) {
  return Response.json(value, {
    status,
    headers: { "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff" },
  });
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

  const workflowRef = repository + "/" + workflow + "@" + allowedRef;
  if (claims.repository_id !== "1360288723" || claims.repository_owner_id !== "326086844" ||
      claims.sub !== "repo:" + repository + ":environment:" + environment ||
      claims.environment !== environment || claims.ref !== allowedRef ||
      claims.workflow_ref !== workflowRef || claims.event_name !== "workflow_dispatch" ||
      claims.runner_environment !== "github-hosted" || claims.run_attempt !== "1" ||
      typeof claims.run_id !== "string" || !/^\d{1,20}$/.test(claims.run_id) ||
      typeof claims.sha !== "string" || !/^[a-f0-9]{40}$/.test(claims.sha) ||
      claims.workflow_sha !== claims.sha) {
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
