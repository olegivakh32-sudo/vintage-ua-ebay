# LOTNEXO readiness register

| Component | State | Evidence or remaining work |
|---|---|---|
| Supabase encrypted chunk transport, checkpoint and return | Previously verified | Both synthetic archive sizes passed the Cloud-only round trip. Reused by the managed transport. |
| Android OpenPGP and offline Base64 | Previously verified | Owner confirmed both signatures and both clipboard sizes. Retained as an operator fallback. |
| Old manual GitHub transport | Retired | Run #47069623486 stopped before downloading an archive due to SMALL byte length. No rerun. |
| Managed dispatch, archive intake, receipt and cleanup | Live transfer and scheduled retention verified | Protected GitHub dispatch, encrypted archive download, receipt verification, acknowledgment and normal collection cleanup passed in run 47424984748. |
| GitHub OIDC and Supabase registry | Deployed and verified | Edge Function v3 targets the dedicated schema and accepts the exact immutable GitHub OIDC subject. The owner verified live RLS and client-role permissions. Run 47424984748 claimed its registered job. |
| LOT-004 | Six originals transported by P095. Paid approval pending | The private photo package and cover selection were verified in run 47430511737. Live analysis requires an explicit approval bound to the new seal and a protected processor integration. |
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
retention. The current status is recorded in the live acceptance entry below.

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
| P095 · керований транспорт | Реєстрація, OIDC-видача маніфесту, відновлення передачі, квитанція, очищення | Локальний інтеграційний тест пройшов. Міграції застосовано, Edge Function v2 активна. Наскрізна передача й квитанція підтверджені у GitHub run 47424984748 з Edge Function v3. |
| P095 · експлуатація | Моніторинг окремих етапів, обмежені повтори, захист даних, контроль витрат, квот і API-лімітів | Планове очищення підтверджено GitHub run 47470457542 і станом реєстру та Storage. До приймання виміряти квоту й час виконання, перевірити відмову та відновлення, резервне копіювання й відновлення даних, які мають зберігатися. |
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


### P095 · реєстрація та приймання в production · 2026-12-04

- GitHub підтвердив гілку `p095-managed-transport` на `2e3c493`. Погоджений workflow
  зареєстровано єдиним файлом на `main` у `447b1ba`. GitHub підтвердив стан
  `active`, ID `441387055`. Виконавчий тег залишився на `e23903e`.
- Supabase Management GET, PATCH і повторний GET повернули HTTP 200.
  Data API відкриває тільки `lotnexo_transport`. Читання з `service_role`
  повернуло HTTP 200, профіль `public` відхилено з HTTP 406, запит без ключа
  відхилено з HTTP 401. Власник підтвердив у SQL Editor, що RLS увімкнено
  й політик немає. `anon` і `authenticated` без BYPASSRLS і без прав на
  схему, таблицю, стовпці та RPC. `service_role` має відповідні права й BYPASSRLS.
- [Прогін 47423504404](https://github.com/olegivakh32-sudo/vintage-ua-ebay/actions/runs/47423504404)
  використав наявний тестовий архів Holdout10. Дві зашифровані частини
  завантажено, завдання зареєстровано, dispatch прийнято. Захищений runner
  пройшов checkout та встановлення залежностей. Крок отримання архіву
  завершився з кодом 1, `run_id` у Supabase залишився порожнім. Підписаний
  CDN URL журналу повернув Forbidden із Cloud. Точна причина збою
  на кроці отримання, OIDC claim і повернення квитанції ще не підтверджені.
- Погодинне очищення зареєстровано на хвилині 23. Для цього завдання
  `cleanup_after` становить 2026-12-05 00:55:33 за Києвом. Після планового
  запуску перевірити `cleaned_at`, очищення payload і порожній префікс
  Storage. Готовність P095 до експлуатації очікує успішної передачі й доказу
  фактичного планового очищення. Витрати цього прогону $0.

### LOT-004 · підготовка реального аналізу · 2026-12-04

- Підготовлено критерії входу для запечатаного оригіналу: 6 фото,
  16 926 770 байтів, SHA-256 `065dbd6f818425bd2dcb19955c566f16d00e7272999e5bfa9a7313be1392ef43`.
  Архів такого розміру не знайдено в доступній робочій області.
- Поточний транспорт повертає зашифровану квитанцію перевірки архіву.
  Існуючий захищений сценарій LOT-004 має окремий шлях отримання вхідних
  даних. Перед аналізом погодити підключення процесора до підтвердженого
  транспорту та перевірити безплатний preflight на точному оригіналі.
- Поточний розрахунковий резерв $0,9235, погоджуваний ліміт $0,93.
  Тарифи мають чинність до 2026-12-11, після цього їх треба оновити перед
  запуском. Окреме погодження обов'язкове. Платний запуск і резервування
  не виконувались. Витрати $0.


### P095 · виправлення незмінного GitHub OIDC sub · 2026-12-04

- Для run 47423504404 журнал підтвердив `TRANSPORT_CONTROL_HTTP_403`.
  GitHub API повідомив `use_immutable_subject: true` і префікс
  `repo:olegivakh32-sudo@326086844/vintage-ua-ebay@1360288723`.
  Раніше Edge Function звіряла `sub` зі старим префіксом без ID.
- Коміт `610361a` і розгорнута Edge Function v3 звіряють точний незмінний
  префікс для захищеного середовища передачі й для планового запуску з
  `main`. Підпис, issuer, audience, ID власника та репозиторію,
  workflow ref, тип події, середовище, тег і номер спроби перевіряються.
- [Прогін 47424984748](https://github.com/olegivakh32-sudo/vintage-ua-ebay/actions/runs/47424984748)
  на погодженому тезі `e23903e` завершився успішно. Реєстр прив’язав
  завдання до цього run. Штатний `collect` перевірив зашифровану
  квитанцію й порожній префікс Storage після видалення тимчасових об’єктів.
- Окрема перевірка планового очищення використовує попереднє завдання
  `ae45aa30-3f5f-4115-943d-90147cbf2baf` після завершення строку
  дії підписаних URL о 00:55:33 5 грудня за Києвом. Витрати $0.

### LOT-004 · автоматизована підготовка та оцінка доказів · 2026-12-04

- Робоча гілка `lot004-automated-analysis`, коміт `b1f0b83`. Додано
  безкоштовний пошук запечатаного ZIP за розміром і SHA-256, перевірку
  шести оригіналів, порядку кадрів, контрольних сум, форматів і
  дублікатів. Огляд кадрів і кошторис записуються в приватний звіт.
  Пошук у `/workspace` і `/tmp` повернув `ORIGINALS_NOT_FOUND`.
- Ізольований процес аналізу використовує наявні етапи розпізнавання,
  пошуку, атрибутів, SEO, таксономії, ринкових продажів, доставки,
  митних джерел і Compliance Engine. Додано спільний комерційний звіт
  із перевірками доказів, підтвердженням HOLD і журналом витрат.
  Після зупинки звіт можна перебудувати з наявних приватних доказів
  без повтору платних запитів. Блокування повторного резервування й
  невизначених витрат забезпечує наявний захищений процес.
- Пройшли 11 локальних перевірок `test_owner_photo_trial`. Офлайн-повтор
  на наявній картці зберіг `REVIEW` і відсутність підтвердженої ціни
  та митного коду. Попередній
  [безкоштовний preflight 46743439033](https://github.com/olegivakh32-sudo/vintage-ua-ebay/actions/runs/46743439033)
  підтвердив метадані моделі, підрахунок токенів і читання eBay Taxonomy для
  синтетичного пакета. Його не повторювали. Приймання реальних фото,
  інтеграція аналізу з P095 та живий запуск ще не підтверджені.
  Робочу версію, Render і HOLD не розгортали.
- Локальна підготовка:
  `python -B owner_lot_pipeline.py intake /path/to/private-input --report /path/to/private-intake.json`.
  Безкоштовне відновлення звіту:
  `python -B owner_lot_pipeline.py review /path/to/private-evidence --report /path/to/review.json`.
  Поточні витрати $0, резерв майбутнього запуску $0,9235, ліміт $0,93,
  запуск лише після окремого погодження.


### LOT-004 · отримання оригіналів і безкоштовна підготовка · 2026-12-04

- Власник надав `LOT-004-HOLD.zip`, 22 529 502 байти, SHA-256
  `a2ab0f7e908ce1344ded211ee580fccb85730a19f548ad773d9660be7b50aa8c`.
  ZIP пройшов CRC, усі 19 файлів даних збіглися з SHA-256 у маніфесті.
  Перевірено 6 різних фотооригіналів. Підпис HOLD окремо не
  автентифіковано, для цього потрібен код відновлення.
- Збережено нумерацію оригіналів 1–6, головне фото №5 і порядок показу
  `5,4,1,2,3,6`. Новий фотоархів із прив’язаним порядком має
  16 927 067 байтів і SHA-256
  `e0f24e7a58a65e1c63caa3d283f40538604c4e750ee781ef4ba82fc2ffd9061f`.
  Пакет містить оригінали й метадані вибору. Вихідний HOLD збережено.
- [P095 run 47430511737](https://github.com/olegivakh32-sudo/vintage-ua-ebay/actions/runs/47430511737)
  передав новий фотоархів чотирма зашифрованими частинами. Cloud перевірив
  квитанцію й видалив тимчасові об’єкти штатним `collect`.
  Окрема перевірка планового очищення простроченого завдання залишається відкритою.
- У гілці `lot004-automated-analysis` на `aeccc2f` підготовлено
  повторюваний імпорт, перевірку якості, приватний звіт за історичними
  даними HOLD і пакет на окреме погодження витрат. Збережені атрибути
  та SEO доступні для перегляду. Compliance має статус `REVIEW`.
  Свіже розпізнавання, пошук, перевірена категорія, зіставні продажі,
  підтверджені виміри для доставки й митні кандидати ще відсутні.
- Попередній безкоштовний preflight підтвердив доступ до постачальників.
  Нова контрольна сума відрізняється від закріпленої в старому платному
  сценарії. Перед платним запуском потрібні окреме погодження цього
  пакета і прив'язка захищеного процесора до P095. Резерв $0,9235,
  ліміт $0,93, перегляд тарифів 2026-12-11. Платних запитів або
  резервувань не було. Витрати $0.

### LOT-004 · захищений процесор P095 і контрольний пакет · 2026-12-04

- Захищений процесор закріплено на `f46833c`. Реєстрація workflow на
  `main` у `411de82`, GitHub workflow ID `441428328`, стан active.
  Edge Function v4, джерело `79538b2`, приймає окремий маршрут /analysis
  лише для точних workflow, тегу, ревізії та середовища. Тег погодження
  `p096-lot004-managed-approved` і його правило допуску відсутні.
- Після окремого погодження й доставки job процесор автоматично перевіряє
  точний фотоархів, головне фото №5 і порядок `5,4,1,2,3,6`, виконує
  безкоштовний preflight і атомарно створює спільний з попереднім
  процесором GitHub ref одноразового резервування. Неоднозначна
  відповідь закриває запуск. Оплачені етапи використовують чинний
  покроковий контроль витрат і журнал без повторних платежів.
- P095 повертає зашифровані результати або приватну причину зупинки.
  Звіт містить спостереження й рішення щодо джерел, підтверджені
  атрибути, SEO, категорію, дані продажів, доставку, митні кандидати,
  Compliance та облік витрат. Непідтверджене залишається на REVIEW.
- Новий офлайн-контракт підтвердив відмову для неправильного тегу,
  ревізії, повторної спроби та відсутність виклику генерації при відмові
  в резервуванні. Приватний контрольний пакет звірено з квитанцією
  47430511737. Ліміт $0,93, резерв $0,9235. Платний workflow ще не
  запускався, витрати $0. Планове очищення перевіряється окремо після
  фактичного запуску, тестовий запис ще не досяг cleanup_after.

### LOT-004 · погоджений платний запуск заблоковано правилом допуску · 2026-12-04

- Власник погодив один запуск із сумарним лімітом $0,93. Повторно
  звірено шість оригіналів, SHA-256 запечатаного фотоархіву, вибір
  фото №5, порядок кадрів, чинність тарифів і резерв $0,9235.
- Підтверджено локальне відновлення зашифрованого звіту за ключем
  конкретного завдання P095. Чинний worker `7e9d8ce` закріплено в
  Edge Function v5, джерело `3d66a34`. Інша ідентичність run
  не може розшифрувати результат.
- GitHub відхилив POST правила точного тегу `p096-lot004-managed-approved`
  у `p094-vision-pilot` з HTTP 403, `Resource not accessible by integration`.
  Правило відсутнє. Тег погодження не створено, workflow не диспетчеризовано,
  резервувальний ref відсутній. Захищений preflight цього запуску ще
  не виконався. Платних запитів 0, витрати $0. Звіту реального аналізу
  та оцінки якості ще немає.
- На момент перевірки `cleaned_at` початкового завдання P095 порожній.
  Воно стає придатним до планового очищення 5 грудня о 00:55:33 за Києвом.

### P096 · результат погодженого прогону LOT-004 · 2026-12-04

- Точне правило Tag підтверджено у `p094-vision-pilot` (ID 69562514).
  Тег `p096-lot004-managed-approved` і одноразовий резервувальний ref
  вказують на перевірену ревізію `7e9d8ce`. Один
  [прогін 47433088920](https://github.com/olegivakh32-sudo/vintage-ua-ebay/actions/runs/47433088920)
  пройшов захищений preflight моделі й eBay Taxonomy, отримав шість
  оригіналів через P095 і повернув приватний звіт. Після collect запис
  підтверджено й тимчасові об'єкти передачі видалено.
- GitHub позначив прогін успішним за доставкою звіту. Аналіз фото
  зупинив бюджетний gate `TOKEN_COUNT_OUTSIDE_APPROVAL`: 14 001 токен
  за межі 8 000. Дослідження пропущено. Платні запити 0, обліковано
  $0, неврегульований резерв $0. Одноразовий ref збережено.
- Комерційні перевірки 0 із 8, ізольований HOLD відновлено з шістьма
  оригіналами. Точність розпізнавання не оцінюється. Категорія, ціна,
  доставка й митний код не підтверджені. Compliance REVIEW.
  Повтору або публікації не виконували.

### LOT-004 · адаптивний бюджет і повторне погодження · 2026-12-04

- Ізольований процесор у гілці `lotnexo-adaptive-budget` на
  `16ea8268ab3237d00baef6603b2d301f75f8e63c` підтримує пакети з 1–24 оригіналами. Безкоштовно
  рахує точний фото-запит, обчислює доступні токени з залишку після
  резерву всього дослідження й перевіряє сумарний максимум до генерації.
  Для завеликого входу перевіряє похідні повнокадрові копії з обмеженим
  масштабуванням. Порядок і параметр деталізації зберігаються. Якщо
  жоден варіант не вкладається, результат REVIEW без списання.
- Дослідження має власний безкоштовний підрахунок фактичного запиту
  перед відправленням. GitHub ref резервується лише перед першим
  допущеним платним запитом. Неоднозначний платний результат закриває
  прогін. Локально пройшли 15 тестів, включно з 1 і 24 оригіналами,
  похідними копіями, верхньою межею та одноразовим резервуванням.
- За фактичним підрахунком run 47433088920 для LOT-004 повний кадр
  вкладається: 14 001 із 14 500 токенів. Максимум фотоетапу $0,024001,
  резерв дослідження $0,9055, разом $0,929501 із $0,93.
  Перед майбутнім запуском потрібен новий підрахунок точного запиту.
  Жива якість розпізнавання й ціль 90% ще не підтверджені.
- Попередній ref резервування існує на `7e9d8ce` і залишився чинним.
  Пакет повторного погодження підготовлено. Новий дозвіл і захищений
  запуск не активовано. Робочу версію не розгортали. Витрати $0.

### LOT-004 · новий дозвіл, ізольоване розгортання та правило допуску · 2026-12-05

- Власник погодив один новий запуск LOT-004 із повною деталізацією,
  лімітом $0,93 і розрахунковим максимумом $0,929501. Перевірено
  приватний облік run 47433088920: платних запитів 0,
  метеринг $0, неврегульований резерв $0. Попередній ref
  `p094-lotnexo-lot004-093-reserved` лишився на `7e9d8ce`.
- Адаптивна ревізія `47d1b6f` закріплена в P095 Edge Function v6,
  джерело `6d46983`. Workflow оновлено на `main` у `ed1b7a4`.
  Для цього дозволу процесор зберігає повні кадри або зупиняється.
  Він має перевірити попередній ref і створити один окремий
  `p096-lot004-r2-reserved` після точного безкоштовного підрахунку.
  Чотири локальні тести адаптивного контролю пройшли.
- GitHub відхилив додавання правила типу Tag
  `p096-lot004-managed-approved-r2` до `p094-vision-pilot`
  з HTTP 403 `Resource not accessible by integration`.
  Правило відсутнє, новий тег і ref не створено, прогін не
  диспетчеризовано. Нових витрат $0. Якість реального аналізу
  очікує запуску. Планове очищення P095 ще не підтверджено.


### P095 · планове очищення підтверджено · 2026-12-05

- [GitHub run 47470457542](https://github.com/olegivakh32-sudo/vintage-ua-ebay/actions/runs/47470457542)
  виконав успішний cleanup подією schedule з main. Supabase записав
  cleaned_at 2026-12-05 04:56:56,898 за Києвом для простроченого завдання
  ae45aa30-3f5f-4115-943d-90147cbf2baf в інтервалі цього job.
- Окреме читання підтвердило порожній payload і відсутність об'єктів
  у приватному префіксі Storage. P095 прийнято за транспортом і
  плановим очищенням.

### P096 · контрольований адаптивний аналіз LOT-004 · 2026-12-05

- Точне правило GitHub Environment підтверджено (ID 69593886). Тег
  p096-lot004-managed-approved-r2 і новий одноразовий ref вказують на
  47d1b6f. Попередній ref лишився чинним на 7e9d8ce. Один
  [прогін 47482265138](https://github.com/olegivakh32-sudo/vintage-ua-ebay/actions/runs/47482265138)
  отримав шість оригіналів через P095 і виконав фотоаналіз та дослідження.
  Повна деталізація, 14 001 із 14 500 токенів і максимум $0,929501.
- Фактичний облік $0,049667: фото $0,017461, дослідження $0,032206.
  Неврегульований резерв $0. Оплачені етапи виконано по одному разу.
  Приватний звіт доставлено й автентифіковано, об'єкти передачі
  видалено штатним collect.
- Підтверджено видимі ознаки пари знаків, підготовлено SEO. Точне
  призначення й походження лишаються гіпотезами. Категорія, ринкова
  ціна, доставка й митний код не підтверджені. Compliance REVIEW.
  Комерційне покриття 4 із 8, точність 90% не підтверджено без
  незалежного еталона. Публікацію не виконували.

### P097 · аудит і повторне використання комерційних доказів · 2026-12-05

- Аудит прогону 47482265138 повторно використав 38 URL. Точна
  атрибуція не пройшла перевірки незалежності, первинного доказу й
  точного збігу. Категорії відхилено через тип або непідтверджений
  період. Ціна очікує підтвердження формату продажу та зіставних
  завершених угод. Доставка очікує вимірів пакунка, митниця —
  підтверджуваних джерел. Compliance REVIEW.
- Гілка p097-commercial-evidence містить CLI повторного аудиту,
  пошукові запити з ознак і маркувань, безкоштовний пошук Internet
  Archive, семиденний приватний кеш джерел, перевірку категорій,
  зіставних продажів, тарифу UA → US та митних кандидатів. Internet
  Archive був недоступний у Cloud. Використано наявні URL.
- Незалежне оцінювання відокремлює точність перевірених прогнозів
  від покриття еталонних полів. LOT-004 має 4 із 8 комерційних
  перевірок і не має незалежного еталона для оцінки точності 90%.
- Підготовлено перевірку підписаних дозволів і одноразове
  резервування за UUID для стабільної ревізії worker. Інтеграція
  приватного маніфесту, налаштування довіреного ключа й захист
  namespace резервувань потрібні перед активацією.
- Пройшли 19 локальних тестів. Платних запитів P097 не було,
  витрати $0. Робочу версію не розгортали.

### P098 · постійний допуск, незалежні еталони і ринки · 2026-12-05

- Кандидат у гілці p098-automation-quality, worker d71e1c7,
  інтеграція 0555326. Для випуску передбачено один точний стабільний тег.
  Для лота використовується окремий підписаний дозвіл, прив'язаний до
  SHA-256 архіву, SHA worker, строку дії та ліміту. P095 переносить
  дозвіл у приватному маніфесті. Runner перевіряє підпис до preflight
  і резервує UUID у GitHub після підрахунку й до першого списання.
  Статус і збір результату відокремлено від повторного запуску.
- Підготовлено CLI підключення з основної програми, окремий захищений
  workflow і CI лише для безкоштовних тестів. Для активації потрібні
  довірений ключ власника, захист reservation refs у GitHub, правило
  стабільного тегу випуску й реєстрація workflow та broker. Реальне
  наскрізне виконання P098 ще не перевірено. Робочу версію не змінювали.
- Постійний еталон використовує 57 документованих товарів
  (49 музейних, 8 сучасних), 163 еталонні поля. Вимірювач рахує
  точність і покриття окремо, підтримує числові допуски та одиниці.
  Для ціни, категорії й доставки потрібні додаткові незалежні
  еталони. Нових прогнозів немає, 90% і 100 лотів на день не підтверджено.
- Порівняння США й України використовує окремі завершені продажі
  та датований курс НБУ. LOT-004 все ще потребує підтвердження формату
  продажу та зіставних угод. Internet Archive і Wikidata недоступні
  з цього Cloud, аудит використав 38 раніше зібраних URL.
- Пройшли 4 нові локальні тести P098. Платних запитів не було. Витрати $0.

### P098 · практичне приймання та активація · 2026-12-05

- Worker a721446, інтеграційна гілка 8ed78d7, P095 Edge Function v7
  ACTIVE. Workflow зареєстровано на main у 4374299, ID 441733442,
  стан active. Тег випуску відсутній. Приватний підписаний маніфест
  має окремий нульовий режим валідації без ключів платних провайдерів.
- GitHub API повернув 403 Resource not accessible by integration
  для створення Tag rule і Ruleset, а також для читання змінної
  публічного ключа. Довірений ключ для підпису дозволів не підтверджено.
  Наявні ключі Supabase, P095 та тунелю використано лише в межах їхніх
  призначень. Інструкції власнику зібрано в P098-INTEGRATION.md.
- Локальне приймання перевірило підписаний manifest, цілісність
  архіву, зашифрований результат, відмову при підміні та блокування
  повторної диспетчеризації. Тест резервування підтвердив відмови
  при перевищенні бюджету й повторі. Межі GitHub і Storage були
  змодельовані. Живий нульовий прогін очікує rule, ruleset і ключ.
- Історичні результати охоплюють IDs усіх 57 товарів: 56 UNRESOLVED
  і 1 CORRECT_EXACT_MODEL, тобто 1,75% розв'язання на рівні товарів.
  Для 163 еталонних полів немає нових передбачень, покриття 0%,
  точність не оцінюється. Історичні мітки не містять пофайлової
  прив'язки прогнозів, тому їх не зараховано як нові виміри.
- Навантаження: 100 локальних перевірок підпису, SHA та шести
  оригіналів за 1,452 с на чотирьох виконавцях, p95 0,077 с.
  Для 100 лотів за добу потрібно 4,167 лота на годину.
  Пропускну здатність GitHub, Supabase та живого аналізу цей
  замір не підтверджує. Витрати $0.

### P098 · захищений стабільний тег і підпис власника · 2026-12-05

- GitHub підтвердив Tag rule 69599109 у p094-vision-pilot. Ruleset
  LOTNEXO Analysis Protection 28806536 активний, охоплює стабільний
  тег і префікс резервувань, забороняє update, deletion і
  non_fast_forward. Список винятків порожній. Тег
  lotnexo-analysis-stable-v1 створено на закріпленій ревізії a721446.
  Журнал фактичних evaluations GitHub інтеграція не може читати
  (HTTP 403). Руйнівних спроб зміни захищених refs не виконували.
- Спеціалізований ключ підпису ще не підтверджено. Читання змінної
  LOTNEXO_GRANT_PUBLIC_KEY через інтеграцію повертає HTTP 403.
  Підготовлено точний нульовий дозвіл LOT-004, інструкцію Android
  та локальний підписувач OpenSSL. Приватного ключа чи токена в Cloud
  не створено. Для живого приймання потрібні підтверджений публічний
  ключ середовища й відокремлений підпис власника.
- Workflow 441733442 активний, P095 Edge Function v7 активна.
  Живий нульовий запуск ще не диспетчеризовано. Витрати $0.

### P098 · прийнято підпис Android, живий запуск очікує GitHub · 2026-12-05

- Власник підписав нульовий дозвіл на Android у Termux. Вбудований
  Base64 відновлює grant.json і sign-grant.sh, SHA-256 перевіряється
  до виконання. OpenSSL підписує точні байти й локально перевіряє
  відокремлений raw-підпис. Передаються лише 64-байтовий підпис
  і публічний ключ Ed25519 у hex. Приватний ключ і пароль
  залишаються на телефоні.
- Підпис повторно перевірено на оригінальних байтах grant.json,
  SHA-256 1dddd4a75b51580063f1f87ad0d377cb6689cbdb688a51d8b709c4c431038351.
  Лот LOT-004, бюджет $0, SHA-256 фотоархіву збігається, ревізія
  a721446 відповідає стабільному тегу. Дозвіл чинний до
  2026-12-11 08:35:15 за Києвом.
- Локальна перевірка PASS. Читання LOTNEXO_GRANT_PUBLIC_KEY у
  p094-vision-pilot повертає HTTP 403 Resource not accessible by
  integration. Власник має підтвердити, що значення змінної
  точно збігається з наданим grant.json.public.hex. Живий тест
  не диспетчеризовано. Workflow не має прогонів, ref цього дозволу
  відсутній. Витрати $0.

### P098 · живе нульове приймання PASS · 2026-12-05

- За підтвердженням власника публічний ключ встановлено в захищеному
  GitHub Environment. Пряме читання змінної інтеграцією все ще
  повертає HTTP 403. Захищений runner підтвердив відповідність
  ключа, перевіривши підпис точного дозволу до завантаження архіву.
- [GitHub run 47505937184](https://github.com/olegivakh32-sudo/vintage-ua-ebay/actions/runs/47505937184)
  успішний на a721446, спроба 1. Розшифрована квитанція P095 має
  VALIDATED_WITHOUT_GENERATION, 6 SHA-256 оригіналів, 0 платних
  запитів і budget_reserved=false. Ref резервування відсутній.
  Результат прийнято, тимчасові об'єкти передачі штатно видалено.
- Підпис Termux/OpenSSL, GitHub admission і приватна доставка
  підтверджені одним живим прогоном. Наступний етап — незалежні
  еталони комерційних полів і заміри пропускної здатності без генерації.
  Живий платний сценарій P098 не перевіряли. Витрати $0.

### P099 · комерційна якість і локальна продуктивність · 2026-12-05

- P098 завершено PASS на захищеній базі a721446. Ізольована
  p099-commercial-quality (c405ca1) додає відтворюваний аудит,
  без зміни робочої програми. Пройшли 19 локальних тестів
  HOLD, порядку фото, ізоляції трьох лотів, відновлення,
  CLEAR / REVIEW / BLOCK та правил підрахунку.
- H10: ідентичність 7/7 із покриттям 7/10, бренд і модель
  кожен 1/1 із покриттям 1/2, матеріал 1/1 і 1/8, каталожні
  розміри 3/3 і 3/8. R10: ідентичність 2/6 і 2/10,
  матеріал 4/5 і 4/10, каталожні розміри 5/5 і 5/10.
  Непідтверджені відповіді входять у консервативний показник.
- Для назви, стану, дефектів, фактичних вимірів, ваги, категорії,
  SEO, ціни, доставки й ТН ЗЕД немає придатних пар
  незалежного еталона й прогнозу. Комерційний критерій 90% FAIL.
- 100 локальних архівних оцінювань за 0,006578 с, p95 0,000063 с.
  Живу пропускну здатність 100 лотів на добу не підтверджено.
  Платних операцій не було. Витрати $0.

### P100 · точна каталожна ідентичність і нульовий replay · 2026-12-05

- Ізольована гілка p100-commercial-accuracy (9b5f2e0) зафіксувала
  весь набір із 19 обов'язкових регресій P099 у CI. Пройшов 21
  локальний тест. Зафіксовано ResourceWarning незакритого файла.
- Точний каталог тепер передає назву у структурований тип, якщо
  підтверджено музейне джерело й фото-збіг та відсутня суперечність.
  Replay уточнив R10-02 і 10, а також назву R10-01. R10-03 і
  матеріал R10-10 уже уточнювались на a721446. R10-05 лишився
  пряжкою без підтвердженого призначення. На H10 та N12 типи
  22 лотів не змінилися. Підтвердження 90% ще відсутнє.
- Зібрано 13 записів виробників і 32 заморожені еталони когорт;
  джерела США й України відокремлені від доказів для конкретного
  лота. Незаповнені поля не зараховані до точності.
- 5 локальних end-to-end нульових replay: медіана 0,1978 с,
  максимум 0,324 с. GitHub та Supabase моделювалися. Попередній
  живий P098 workflow тривав 31 с, job 24 с. Черга, мережа,
  підписані дозволи та квоти лишаються об'єктами заміру для
  цілі 100/добу. Платних запитів не було. Витрати $0.

### P101 · незалежна комерційна валідація · 2026-12-05

- Ізольована гілка p101-commercial-validation зберігає 21 регресію.
  Пройшли 27 офлайн-тестів, включно з 24 фото, відновленням
  редактора, HOLD, порядком фото, ізоляцією і CLEAR / REVIEW / BLOCK.
  Попередження ResourceWarning лишилося без падіння.
- На тій самій замороженій основі ідентичність R10 зросла з 3/6
  (50%) до 5/6 (83,33%) за покриття 3/10 → 5/10. Скорочені
  документовані назви оцінено однаково для обох версій. H10/N12
  не змінилися. П'ять наявних матеріалів збігаються з каталогом;
  покриття 5/10 і приросту P100 у цьому полі немає.
- Додано інвентар 56 наявних заморожених записів із посиланнями
  та контрольними сумами. Еталони конкретних екземплярів і
  комерційних полів залишаються неповними. Комерційний PASS
  і 90% не підтверджено. Нових змін розпізнавання не внесено.
- Історичний P098 run 47505937184: 7 с до старту job,
  6 с встановлення залежностей, 10 с worker, 31 с до кінця
  workflow. Підготовлено план живого заміру черги, мережі,
  квот і відновлення. Живе навантаження 24 фото та 100/добу
  не підтверджено. Нових дозволів і запусків не було. Витрати $0.

### P102 · відновлення каталожних доказів · 2026-12-05

- Гілка p102-commercial-evidence, 658245f. R10-05 залишався
  на рівні Buckle, оскільки точний музейний запис не був у
  збереженому пошуку. Додано обмежений пошук за типом у
  відкритому каталозі CMA й перевірку точного збігу фото.
  Схожий результат не стає фактом. Cloud повернув proxy 403,
  тому R10-05 лишився REVIEW.
- Виправлено кеш, який дозволяв архівним URL заблокувати новий
  пошук. Незалежна контрольна фікстура підтвердила точний збіг
  і відмову при чужому фото. Усі 27 регресій збережено в CI,
  пройшли 30 локальних тестів. ResourceWarning локального файла
  ще спостерігається.
- R10 без нових доказів: 5 правильних, 1 непідтверджена відповідь,
  4 відсутні. Точність відповідей 5/6 = 83,33%, покриття 5/10 = 50%.
  До P100 було 3/6 і 3/10. P102 не змінив фактичний бал. Із 56
  унікальних заморожених записів 56 придатні для типу, 48 для
  матеріалу, 5 для бренду, 5 для моделі. Для решти запитаних
  полів ці 56 записів не містять придатних еталонів.
- Інвентар зберігає 13 наявних записів виробників. Безкоштовний
  доступ до CMA, виробника, eBay, тарифів, НБУ й US HTS цим
  маршрутом Cloud не підтвердився через proxy 403.
- Для живого нульового заміру підготовлено недиспетчеризований
  дозвіл із новим UUID та програму P102-ZERO-LOAD.md. Потрібен
  підпис власника чинним ключем. Попередній дозвіл не використано.
  Платних і нових живих запусків не було, витрати $0.

### P103 · офіційні джерела й свіжий нульовий дозвіл · 2026-12-05

- P103 додає локальний пошук за підтвердженим брендом і точною
  моделлю. Каталожні характеристики лишаються довідкою моделі
  з URL, датою та обмеженням застосовності. 32 тести PASS, включно
  з 30 регресіями. Наявне ResourceWarning локального файла лишилося.
- Перевірено доступ через Cloud до офіційних напрямів виробника,
  eBay, Укрпошти, НБУ та USITC. CONNECT proxy HTTP 403 для всіх
  перевірених маршрутів. Законні альтернативи й межі доказу в
  P103-SOURCES.md. Нових комерційних значень не додано.
- Підготовлено новий окремий нульовий grant LOT-004 зі SHA-256,
  стабільною ревізією a721446 та новим UUID. Чекає відокремленого
  підпису власника. Нічого не диспетчеризовано, старий дозвіл
  не використано. Витрати $0.

### P103 · заміна ключа власника, перевірка до активації · 2026-12-05

- Новий ключ створено на Android. Локально підтверджено 64-байтовий
  підпис Ed25519 на точних байтах rotation-validation-grant.json.
  Дозвіл LOT-004 має бюджет $0, ревізію a721446, точний SHA-256
  фотоархіву та чинний до 11 грудня 2026 о 13:14:42 за Києвом.
- Старий шлях ed25519-private.pem у приватному каталозі
  $HOME/.lotnexo-grant та історію P098 збережено. Новий ключ лежить
  у $HOME/.lotnexo-grant/ed25519-p103.*/ed25519-private.pem.
  Точний суфікс вибрав Android mktemp і він відомий із виводу
  Termux. Приватний ключ і пароль не надходили до Cloud.
- Оновлення змінної GitHub і живий нульовий запуск очікують
  підтвердження власника. Витрати $0.

### P103 · живе приймання після заміни ключа PASS · 2026-12-05

- Власник підтвердив оновлення змінної GitHub. Пряме читання через
  інтеграцію повернуло HTTP 403. Захищений runner перевірив підпис
  новим ключем середовища, тож відповідність підтверджено живим
  [run 47516456167](https://github.com/olegivakh32-sudo/vintage-ua-ebay/actions/runs/47516456167).
  Спроба 1, ревізія a721446, шість оригіналів, 16 927 067 байтів.
- Staging, реєстрація й dispatch 13,971 с, черга 7 с, job 21 с,
  отримання архіву, валідація та відправлення квитанції в одному
  кроці 7 с, collect і очищення 3,751 с. Спостережувані 70,534 с
  включають проміжок між завершенням GitHub і запуском collect.
- Квитанція VALIDATED_WITHOUT_GENERATION. Платних запитів 0,
  резервування відсутнє, витрати $0. Supabase payload очищений,
  префікс Storage порожній. Старий ключ і історія P098 збережені.
  Новий ключ на Android: $HOME/.lotnexo-grant/ed25519-p103.*/ed25519-private.pem,
  точний суфікс у виводі Termux.
- P104: репрезентативні архіви з 6 і 24 фото, окремий нульовий
  дозвіл на кожен запуск, заміри staging/worker/collect, квот
  і часу життя URL, потім рівні паралельності 2 і 4. Підтвердити
  100 завершень у 24-годинному вікні та відновлення collect
  за тим самим журналом. Один запуск P103 не доводить ціль 100/добу.

### P104 · підготовка масштабування й ізоляція · 2026-12-05

- Гілка p104-scaling, 161078c. Усі 32 регресії збережено в CI.
  Пройшли 34 локальні тести. Окремо підтверджено ізоляцію пакетів
  6/24 фото та відмову каталогу виробника за гіпотетичною
  ідентичністю. Дані комерційної точності не переоцінювали.
- 2 локальні процеси: 10/10 за 1,229 с. 4 процеси: 20/20 за
  0,706 с. Обидві хвилі перевірили окремі SHA, порядок і
  повноту фото, квитанцію, повторний collect та очищення.
  Провайдери змодельовані, набори різняться за розміром.
  Ці заміри не встановлюють стабільну живу верхню межу.
- Квота GitHub REST: 14 966 із 15 000 на момент перевірки,
  квота runner не підтверджена. Читання метаданих проєкту
  Supabase повернуло HTTP 403. Живі мережеві межі не
  проміряно. P103 — 70,534 с одного циклу, а не виробнича
  гарантія 100/добу. Пропускна здатність генерації не перевірялась.
- Підготовлено шість окремих нульових дозволів для хвиль 2 і 4.
  LOT-004 реальний, п'ять інших архівів є синтетичними
  транспортними фікстурами. Стабільна схема допускає лише один
  архів на grant. Пакет підпису перевіряє новий ключ P103 і
  просить пароль один раз, але створює шість окремих підписів.
  Нових живих запусків і платних запитів не було, витрати $0.

### P104 · передстартова перевірка хвиль заблокована · 2026-12-05

- Повторно звірено SHA-256 усіх шести архівів, окремі UUID,
  нульовий бюджет, ревізію a721446 та чинність дозволів.
  Архів P104-signatures.zip у вкладеннях сесії недоступний.
  Криптографічну перевірку шести підписів ще не виконано.
- GitHub підтвердив публічний репозиторій і активний workflow.
  API обліку GitHub Actions повернув HTTP 403. Supabase
  Management API повернув відсутній дозвіл project_admin_read.
  Залишки квот і нульову вартість не підтверджено.
- Жодну хвилю не диспетчеризовано. Нових запусків і платних
  запитів не було. Витрати $0.

### P104 · шість підписів підтверджено · 2026-12-05

- Підписи отримано як Base64. Усі шість перевірено ключем P103
  на точних байтах дозволів. SHA-256 архівів, чинність,
  нульовий бюджет і ревізія a721446 збігаються.
- Жива диспетчеризація ще закрита через непідтверджені квоти
  GitHub Actions і Supabase. Платних запитів 0, витрати $0.

### P104 · дві живі нульові хвилі PASS · 2026-12-05

- Власник підтвердив доступні безкоштовні квоти. На ревізії
  a721446 виконано рівно шість validation_only, кожен із першої
  спроби. Хвиля 2/2 за 53,329 с, спільна робота runner 23 с
  (47536378118, 47536377538). Хвиля 4/4 за 41,552 с, спільна
  робота всіх runner 14 с (47536461515, 47536461023, 47536461302,
  47536461269). Друга хвиля після перевірки першої.
- Звірено 90 SHA-256 фото в початковому порядку, 6 SHA-256
  архівів, окремі job/run ID, підтвердження отримання та 6
  порожніх приватних префіксів Storage. Сумарний вхід
  52 841 094 байти. Очищення штатним collect.
- Черга 5–7 с, job 15–28 с, collect 2,507–3,019 с.
  Спостережений короткочасний темп транспорту близько 135/год
  і 347/год. Хвилі різнилися обсягами. 100 лотів за 24 години,
  максимальна стабільна межа і генерація оголошень не перевірені.
- Платних запитів і резервувань немає, витрати $0.
  Повторних запусків не було.

### P105 · ізольоване мобільне приймання · 2026-12-05

- p105-mobile-integration, 2f939da. Окремий інтерфейс приймає
  1–24 фото, зберігає побайтові оригінали, SHA-256, чернетку
  та ручний порядок і головне фото. Зміни представлення
  зберігаються окремо від запечатаного архіву.
- Нульовий P095 submit/follow під'єднано до тестової програми.
  Захищений дозвіл звіряється на стабільному worker. Follow
  збирає наявний результат без нового dispatch. Для нової
  живої передачі потрібен окремий чинний підпис власника.
- Із попереднього автентифікованого результату P095 відновлено
  комерційну картку LOT-004 з шести фото, головне №5,
  Pair of insignia tabs. Категорія, ціна, доставка та митні
  кандидати відкриті, Compliance REVIEW. Запуск генерації
  не повторювали. Режими CLEAR / REVIEW / BLOCK залишилися
  в обов'язковому регресійному наборі.
- Пройшли всі 34 попередні й 3 нові тести. Попередження
  ResourceWarning одного локального файла ще спостерігається.
  Робочий Render, HOLD і production не розгортали. Точність
  90%, 100 лотів/добу й новий живий цикл P105 не підтверджені.
  Витрати $0.

### P106 · хмарне мобільне приймання · 2026-12-05

- p106-cloud-acceptance, b8ff80b. Приватний Codex Cloud HTTP Preview
  на порту 3000, ізольований каталог і Waitress. Preview доступний
  протягом роботи середовища, доступ з фізичного Android очікує
  перевірки власником.
- У мобільному Chromium пройшли завантаження 24 фото, редактор,
  вибір головного №24, HOLD, завантаження незмінного ZIP та JSON.
  На Cloud повторний запуск служби зберіг стан LOT-004 і HOLD,
  головне №5, порядок 5, 4, 1, 2, 3, 6 та контрольну суму ZIP.
- Статус, підтверджені й невизначені поля, джерела та історичні
  $0,049667 показано для LOT-004. Нові перевірки коштували $0.
  Непідтверджені комерційні поля LOT-004 залишилися в REVIEW.
- 313 тестів PASS, 7 пропущено; 48 цільових PASS без ResourceWarning. Закрито тимчасові
  multipart-файли регресії HOLD і тестового replay. План приймання
  різних категорій у P106-CLOUD.md. P104 не повторювали.
  Нова жива передача та генерація з інтерфейсу залишаються
  неперевіреними; для передачі потрібен чинний дозвіл на архів.
  Комерційні цілі 90% і 100 лотів/добу не підтверджені.

### P106 · приватне сховище для Render Free · 2026-12-05

- p106-cloud-acceptance, bbb6c7b. Окремий запуск `python p106_render.py`
  зберігає фотоархів, порядок, HOLD, квитанцію й картку в приватному
  bucket `lotnexo-p106-test`. Відновлення заповнює новий локальний кеш.
- RLS SQL підготовлено для окремого Supabase Auth UID. Процес Render
  використовує publishable/anon key і виділеного користувача. Доступ
  власника захищено Basic Auth за HTTPS та перевіркою Origin для POST.
- 14 цільових тестів PASS. Відновлення фото, HOLD, квитанції, картки
  та головного фото перевірено після видалення початкового локального
  каталогу з тестовим постачальником Storage. Перевірено відмову
  стороннім, межу восьми лотів і зупинку після непідтвердженого запису.
- Ліміти: 8 лотів, 1–24 кадри, 10 МіБ/кадр, 24 МіБ/ZIP, 256 КіБ/запис.
  GET Supabase Management API повернув 403. Фактичні квоти, живі RLS,
  повний перезапуск Render з реальним Supabase і HTTPS ще не підтверджені.
  Параметри та приймання описано в `P106-RENDER.md`. Витрати $0.

### P107 · поетапне завантаження Android · 2026-12-05

- Гілка `p107-android-upload`, ревізія `4e55882`. Окремий старт
  `python p107_render.py`. До 24 оригіналів, частини 2 МіБ,
  SHA-256 частини, фото та ZIP. Підтверджені частини переживають
  обрив і перезапуск, зберігаються в приватному bucket P106.
- Автоматична нумерація, відсоток завантаження, мініатюри й
  вибір головного фото торканням. Оригінали та початковий порядок
  збережено. Є скасування незавершеної чернетки.
- 16 цільових тестів PASS. Набір 11 фото (понад 26 214 400 байтів)
  відновлено після перезапуску. Окремо прийнято 24 фото. Звірено
  байти, головне фото, HOLD, захист від підміни та квоту.
  Мобільний Chromium PASS для UI, автоматичного номера та HOLD.
- Ліміти P107: 256 МіБ з резервом стану, 8 лотів, 10 МіБ/фото,
  одна незавершена чернетка. Живі квоти, RLS та приймання фізичним
  Android очікують розгортання на тестовому Render. Підготовлено
  міграцію та чекліст `P107-ANDROID.md`. Витрати $0.

### P108 · відбір фото та аналіз · 2026-12-05

- P107 прийнято власником на фізичному Android: LOT-001 (10 фото)
  і LOT-002 (24 фото), обидва HOLD, порядок і головні фото PASS.
  LOT-001 відновлено після перезапуску Render. Перша спроба
  24 фото не пройшла, повторна пройшла; причина невідома. Витрати $0.
- P108, `p108-photo-analysis`, `dd32a72`. До 48 оригіналів у
  поточному ліміті 256 МіБ зі збереженням частин P107. Точні
  дублікати лишаються в HOLD. Офлайн-відбір оцінює технічні
  підказки й готує до 24 фото для eBay. Основне фото обирається вручну.
- Підготовка приватного пакета для стабільного worker (до 24
  кадрів), окремий SHA-256, захищений нульовий submit та імпорт
  з перевіркою належності пакета. Комерційні невідомі лишаються
  в REVIEW. Генерацію, витрати та публікацію не запускали.
- Повний локальний прогін: 319 PASS, 7 пропущено. Фінальний
  цільовий набір: 20 PASS, зокрема 48 оригіналів і два архіви
  P107 на 10 та 24 фото. У мобільному Chromium імітовано обрив,
  підтверджена частина не передавалася знову. Живі лоти P107
  не змінено. P108 підготовлено до тестового Render; фактичні
  90% точності та 100 товарів/добу не підтверджені.

### P108 · автоматичний аналіз і приймання P107 · 2026-12-06

- За повідомленням власника LOT-003 має 10 фото, головне №5,
  LOT-004 має 24 фото, головне №24. Відновлення після обриву,
  перезавантаження Android і перезапуск Render пройшли. HOLD
  підтверджено інтерфейсом, усі 4 лоти збережено, видимих дублікатів
  немає, інтерфейс показав $0. Незалежна звірка SHA-256, квот
  і негативних сценаріїв RLS лишається відкритою.
- Гілка `p108-automatic-analysis`, `fbae173`. Використано чинний
  захищений адаптивний worker і наявні комерційні оцінки.
  Додано докази на рівні полів, Item Specifics, етапи аналізу,
  прив'язку перевірених вхідних даних до SHA-256 та окремий
  запис результату. 38 цільових тестів PASS.
- Архівний R10: 5/6 = 83,33% ідентифікації, підтверджене
  покриття 5/10. Матеріал 5/5, покриття 5/10. Нового виміру
  точності немає. Replay P096: REVIEW, 2/13 полів із доказовим
  статусом. Archive.org і Wikidata — UNAVAILABLE. Витрати етапу $0.

### P108 · фінальна готовність · 2026-12-06

- `p108-automatic-analysis` c799532: повна регресія 329 PASS,
  0 пропусків. Сім opt-in сценаріїв увімкнено: 100 локальних
  лотів, перезапуск та п'ять loopback тестів. Це не виробничий
  тест 100 лотів/добу.
- Звірено 6 збережених архівів P104 і 90 фото з квитанціями.
  Перевірено формат HOLD P107, 48 оригіналів і відбір до 24.
  Додано довідкові виміри точного каталожного збігу та показ
  узгодженого діапазону аналогів окремо від вимірів фото.
- NOT READY для живого запуску: Supabase Management API 403,
  чинні квоти/RLS та SHA-256 живих LOT-001…LOT-004 відкриті.
  R10 5/6, покриття 5/10; джерела заблоковані на CONNECT 403.
  План `P108-READINESS.md`: один нульовий run після дозволу,
  профіль майбутнього платного аналізу до $0,9300. Витрати $0.

### P110 · результат P109 та якість LOT-004 · 2026-12-08

- GitHub 48014239526 SUCCESS, спроба 1. Один платний запит
  без повторів і пошуку, 33 551 вхідний і 918 вихідних
  токенів, $0,038141. Тимчасові об’єкти прибрано.
- Звірений комерційний результат імпортовано до приватної
  картки Supabase P106, прочитано назад. Оригінальний HOLD
  лишився незмінним. Відображення в кеші Render не перевірено.
- P110 `p110-analysis-quality` 4a9ac22. 24 тести PASS.
  Повернуто три спостереження дефектів із джерельними номерами
  HOLD. Офлайн перевірено 24 фото, OCR-кандидати в 10, GTIN
  відсутній. Пошукові результати — лише підказки. Live-вартість
  у межах цілі $0,04, незалежна точність 90% не встановлена.
  Ідентифікація випуску, габарити, ціна, доставка й УКТ ЗЕД
  залишилися REVIEW. P110 витрати $0.

### P111 · регіональний пошук і аналоги · 2026-12-08

- p111-intelligent-research 6bdafaa. 26 тестів PASS. SHA-256
  зв'язує аудит усіх 24 фото з HOLD. Підказки з фото,
  видимих номерів і GTIN, пошукові маршрути США / ЄС /
  України. Резервний Met після Archive.org і Wikidata.
- Незалежні аналоги допускаються лише за точним SHA-256 або
  точним варіантом. Два окремі джерела для довідкових вимірів.
  Точність і покриття мають окремі знаменники.
- LOT-004 REVIEW, 3/13 полів заповнено, GTIN не знайдено.
  Архівний R10 5/6 точності, 6/10 відповідей, 5/10
  підтвердженого покриття. 90% і 100 лотів/добу не підтверджені.
- Локальне відображення PASS. Зовнішній Render — CONNECT 403.
  P110 імпорт у Supabase перевірено раніше. P111 не змінював
  його, живі сервіси та HOLD. Витрати P111 $0.

### P112 · комерційні поля та експорт фото · 2026-12-08

- Власник підтвердив на Android, що імпортований результат LOT-004
  відображається в живій картці. HOLD та всі 24 фото збережено.
- Ізольована гілка p112-commercial-intelligence, commit 462e953e8e00eca53d76b6c566343b129446c212.
  Захищений ZIP eBay ставить головне фото першим, зберігає порядок
  решти придатних кадрів і додає SHA-256 оригіналів. P109 пакет окремий.
- LOT-004 локально REVIEW. Повнота 3/13, нового незалежного виміру
  точності немає. Орієнтир $12 для 500 г посилки умовний до перевірки
  габаритів за збереженим тарифом Укрпошти. 1,5 г — вага предмета.
  Десять зовнішніх джерел повернули CONNECT 403 у Cloud.
- Регресія 346 PASS, 7 пропущено. Окремі цільові тести 33/33 PASS.
  Цілі 90% і 100 лотів/добу відкриті. Витрати P112 $0.
  Render, main, production і HOLD без змін, публікацій не було.
