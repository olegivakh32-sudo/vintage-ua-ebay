# P109 · захищений GitHub count-only

Workflow `.github/workflows/lotnexo-p109-count.yml` запускається
створенням точного тега `lotnexo-p109-count-v1`. На той самий запуск
захищений Environment надає наявний ключ `P094_PILOT_OPENAI_API_KEY`.
Workflow має тільки contents:read і id-token:write. Worker перевіряє
ZIP LOT-004 (11 фото, 24 259 733 байти, SHA-256
d4f3a4fb7e88b77845ea0b943e2f016f1494db420e13fccffd6adb1e886007b7).
Один запит надсилається лише на `/v1/responses/input_tokens`.
Результат із фактичним count, ознакою fits та бюджетною межею
повертається зашифрованим через чинний P095. Для count понад
12 000 повертається число і fits=false. Приватний ZIP, ключі,
підписані URL та квитанція не потрапляють в GitHub-логи чи artifacts.

## Один раз перед активацією

1. Спочатку виконати захист із кроку 2. Потім у [p094-vision-pilot](https://github.com/olegivakh32-sudo/vintage-ua-ebay/settings/environments/28573065032/edit)
   залишити **Selected branches and tags**, додати правило **Tag**
   з точним шаблоном `lotnexo-p109-count-v1`. Зберегти решту правил
   і наявний секрет. На цьому кроці тег ще не створювати.
2. У [захисті тегів](https://github.com/olegivakh32-sudo/vintage-ua-ebay/settings/rules/28806536)
   додати точний тег до наявного Active ruleset із Restrict updates
   та Restrict deletions. Зберегти поточні шаблони та порожній bypass.
   Окремим правилом тільки для цього тега обмежити **створення**
   (`Restrict creations`) до довіреного власника через bypass
   окремого правила створення. Звичайні учасники репозиторію
   не повинні мати змоги першими створити цей ref. Bypass
   чинного ruleset оновлення та видалення лишається порожнім.
   Правило доступу до гілки або wildcard для тегів не потрібні.
3. Окремо розгорнути Supabase Edge Function `lotnexo-p109-count`
   із цього коміту. Закріпити `LOTNEXO_P109_COUNT_SHA` на повний
   SHA ревізії workflow в конфігурації функції. Для GitHub JWT
   потрібна конфігурація `supabase functions deploy lotnexo-p109-count --no-verify-jwt`.
   Функція сама перевіряє підпис GitHub OIDC, точний digest,
   UUID, репозиторій, середовище, тег, SHA, workflow і спробу 1.
   Чинна функція P095 (включно з очищенням), ролі та bucket
   лишаються чинними. Нових ключів не потрібно.
4. Перевірити залишок безкоштовних квот. Із перевіреного checkout
   і наявними операторськими параметрами P095 виконати один
   `python p109_count_worker.py stage "$JOB_DIR" --archive "$OPTIMIZED_ZIP" --revision "$REVIEWED_SHA"`.
   Job UUID зафіксовано в ревізії. Після успішного staging
   власник створює тег рівно один раз на тому самому SHA:
   `git push origin "$REVIEWED_SHA:refs/tags/lotnexo-p109-count-v1"`.
   Створення тега запускає workflow. Межа для створення після
   staging — 10 хвилин. При неоднозначній відповіді перевірити
   тег і поточний запуск.
5. Після завершення виконати
   `python p109_count_worker.py collect "$JOB_DIR"`.
   Ця команда перевіряє автентичність повернення, показує count
   і прибирає тимчасові об'єкти штатним способом P095.
   Для незавершеної передачі діє штатна політика закінчення строку.

Workflow є доповненням до P109 на базі 461cd04. Він використовує
профіль цього коміту для формування точного запиту підрахунку.
Дозвіл на платний аналіз не потрібен для count-only і не
використовується. Main, Render, production та HOLD не змінено.
