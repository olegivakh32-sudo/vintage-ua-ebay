# LOTNEXO readiness register

| Component | State | Evidence or remaining work |
|---|---|---|
| Supabase encrypted chunk transport, checkpoint and return | Previously verified | Both synthetic archive sizes passed the Cloud-only round trip. Reused by the managed transport. |
| Android OpenPGP and offline Base64 | Previously verified | Owner confirmed both signatures and both clipboard sizes. Retained as an operator fallback. |
| Old manual GitHub transport | Retired | Run #47069623486 stopped before downloading an archive due to SMALL byte length. No rerun. |
| Managed dispatch, archive intake, receipt and cleanup | Implemented on the working branch | Local integration uses a fake registry and Storage. It exercises real AES-GCM, part hashing, output verification, acknowledgment and retryable cleanup. |
| GitHub OIDC and Supabase registry | Implemented, deployment pending | Edge Function verifies GitHub issuer, audience, repository and owner IDs, environment, ref, workflow and revision. SQL atomically binds a registered job to one GitHub run. Provider-side deployment and identity checks remain. |
| LOT-004 | Awaiting transport and owner approval | Confirm deployment and quota, agree on the authorized original input and run the existing protected analysis within $0.93. No analysis or reservation made. |
| Recognition quality ≥90% and 100 lots/day | Unverified product targets | Define a representative labeled set, quality criteria, budget and throughput benchmarks. |
| Attributes, SEO, pricing, category, shipping, customs, compliance, HOLD, Android, and eBay publication | Existing code to assess | Keep each module's release acceptance here. No new live verification or production change in this stage. |

## Managed transport activation

The operator requires the existing Supabase service-role HTTP binding on Cloud.
The initial configuration requires an approved deployment of the migration and
Edge Function to the intended Supabase project. Supabase provides the Edge Function's
service-role identity. The Edge Function pins one approved full Git ref.
Deploy the function with gateway JWT verification disabled for this function only
(`supabase functions deploy lotnexo-transport --no-verify-jwt`). Its first operation
validates the GitHub OIDC JWT against GitHub's JWKS and this application's claims.
Expose only the dedicated `lotnexo_transport` schema in Supabase Data API.
Keep the registry restricted to the service role. The table has RLS enabled
and no client policies. The claim RPC is SECURITY INVOKER and is executable
only by the service role among API roles. Operator and Edge requests select
the dedicated schema with PostgREST profiles. OIDC credentials never enter GitHub
secrets or the workflow inputs. Archive parts remain in the existing private bucket.

The dispatch workflow must be registered on GitHub's default branch before
`workflow_dispatch` becomes available. Follow normal review and approval for that
change. The approved execution ref must be allowed by the existing GitHub Environment.
The workflow contains only the public Supabase project ref. The first live
test must check the real OIDC claims,
permissions, PostgREST function, redacted logs and quota before accepting this route.

## Operator commands after activation

In the operator shell, set only the public project selector
`LOTNEXO_PROJECT` and use the configured HTTP secret.

```sh
python lotnexo_managed_transport.py stage "$job_dir" --archive "$archive" --revision "$reviewed_sha"
python lotnexo_managed_transport.py dispatch "$job_dir" --ref "$approved_ref"
python lotnexo_managed_transport.py collect "$job_dir"
```

The operator staging directory has mode 0700. A job UUID is the only dispatch
input. The worker claims that job using OIDC, downloads and validates the archive,
and returns an encrypted receipt. Collect verifies the result before clearing the
registry payload and deleting exact object names. The job row retains its revision
and run ID. The local dispatch marker prevents a duplicate after an ambiguous CLI
response. Inspect GitHub before deciding how to recover an ambiguous dispatch.
Securely retain the scope journal until receive or cleanup succeeds.

A failed or abandoned job remains inaccessible to the broker after its registry
deadline. Run `python lotnexo_managed_transport.py expire "$job_dir"` once all
signed URLs expire. It removes the recorded Storage objects and registry data.
A partially staged job without a finalized plan needs recovery from its private
scope journal. Provider deployment and GitHub-to-Supabase verification are open release gates.
The workflow includes an hourly retention job. Its OIDC route only accepts a
GitHub-hosted scheduled run of this workflow from main. It clears registered
scopes after all signed URLs expire, eight jobs per invocation. Abandoned
uploads that never reached registration still require their local scope journal.

## P095 activation status

Activation approved. Applied Supabase migration `20261203155451`
(`lotnexo_p095_transport`) with its rollback SQL. Edge Function
`lotnexo-transport` version 1 is ACTIVE. Both claim and cleanup reject a request
without GitHub OIDC with HTTP 401. The function pins the approved transport ref
to `refs/tags/p095-lotnexo-managed-transport`.

The owner confirmed that Data API is disabled. Supabase reported PostgreSQL
`3F000` for the disabled-API placeholder schema. The exact GitHub Environment
Tag rule is present. Migration `20261203182831` moved the registry and claim
function out of `public` to `lotnexo_transport` without changing job data.
Edge Function version 2 is ACTIVE and targets that schema. The pinned worker
tag is unchanged because it uses the Edge endpoint and signed Storage URLs,
without querying PostgREST. Use the updated operator from this branch.

Next, activate Data API with **only `lotnexo_transport`** in Exposed schemas.
Before registering the workflow in main, verify that the scoped service-role
registry read returns 200, requests cannot use `public` as an API profile,
and client roles cannot read the registry or invoke the claim RPC. Then
register only the workflow file, run the protected transport, and verify
retention. The current token cannot configure the Data API.

## Rollback

Disable the managed GitHub workflow first to stop new dispatches and maintenance.
Remove only its registration from main. Disable or delete the new Edge Function
and drain or expire outstanding jobs before rolling back the additive migration.
After verifying the transport registry is empty or its non-sensitive audit data
has been retained, drop only `lotnexo_transport.lotnexo_claim_transport_job(uuid,text,text)`
and `lotnexo_transport.lotnexo_transport_jobs`. Use normal Storage deletion for the recorded
scopes. Keep the existing bucket, unrelated objects, credentials and database
objects in place.

## Automation First · приймання P095 і наступних етапів

Постійні вимоги визначено в [README](README.md#lotnexo--обовязковий-стандарт-automation-first).
Цей файл є єдиним реєстром. Для кожного етапу додаємо статус, дату й ревізію
перевірки, середовище, фактичний результат, відомі помилки та блокери.
За наявності додаємо посилання на прогін і фактичні витрати. Локальна
перевірка, наскрізна перевірка й підтвердження в production мають окремі статуси.

| Етап | Що має працювати автоматично | Поточний стан і критерій приймання |
|---|---|---|
| P095 · керований транспорт | Реєстрація, OIDC-видача маніфесту, відновлення передачі, квитанція, очищення | Локальний інтеграційний тест пройшов. Міграцію й Edge Function не розгорнуто через відсутність доступу до Supabase Management. Після активації підтвердити наскрізний прогін, сигнали про збої, відсутність дублювання й очищення прострочених завдань. |
| P095 · експлуатація | Моніторинг окремих етапів, обмежені повтори, захист даних, контроль витрат, квот і API-лімітів | Планове очищення й CI описано в коді. Роботу у провайдера ще не перевірено. До приймання виміряти квоту й час виконання, перевірити відмову та відновлення, резервне копіювання й відновлення даних, які мають зберігатися. |
| Погоджений LOT-004 | Наскрізна підготовка лота, оцінка якості, додатковий пошук за бюджетом або REVIEW, збереження HOLD | Очікує приймання транспорту й окремого дозволу на платний тест. Ліміт $0,93. Зафіксувати фактичну якість, вартість і стан HOLD. |
| Наступні версії · черга та публікація | Черга від фото до готового лота, ручне коригування за потреби, CLEAR / REVIEW / BLOCK, захищена публікація | Приймання включає перевірку якості та безпеки оновлень, навантажувальний тест цілі до 100 лотів на день, захист від повторної публікації й підтверджену відмову для BLOCK. Публікація лише в погоджених межах. |

### Data API activation via Management API

The Supabase Management OpenAPI schema accepts `db_schema` as a string on
`PATCH /v1/projects/{ref}/postgrest`. The only activation request sent used
`{"db_schema":"lotnexo_transport"}`. Supabase denied it with HTTP 403 and
`Missing required permission(s): data_api_config_write`. No configuration
change was made. Data API remains blocked pending the project-scoped Data API
configuration write permission. Configuration read permission allows direct
verification of the resulting exposed schema list.

After the authorized patch, verify that the configured exposed list equals
exactly `lotnexo_transport`, the service-role operator can access the
registry, and client roles and the `public` API profile are denied. Verify
the Data API is serving requests before registering the transport workflow.

### Data API authorization recheck · 2026-12-04

The owner reported replacing the project-scoped Management API token. The
running Cloud environment reports current observations, the latest published
configuration, ready secret binding, and access to the Management API host.
Authenticated GET still returned HTTP 403. PATCH with only
`{"db_schema":"lotnexo_transport"}` again returned HTTP 403 with
`Missing required permission(s): data_api_config_write`. No remote
configuration was changed. Workflow registration, the live OIDC transport
check, automatic cleanup acceptance and LOT-004 preparation remain pending.

A subsequent owner-reported token replacement was checked on 2026-12-04.
Cloud still reports applied specification revision 10, the latest published
configuration, and a ready binding. The scoped PATCH again returned HTTP 403
with `Missing required permission(s): data_api_config_write`. Cloud's ready
binding reports availability without confirming the underlying credential version
or its provider permissions. P095 remains blocked before Data API activation.
