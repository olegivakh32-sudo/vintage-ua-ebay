# Приватне завантаження APK P115

Публікувальник використовує чинний приватний бакет `lotnexo-p116-backups` проєкту `ckkhsyljhwxodpucbomn`. APK зберігається під окремим префіксом `android/p115/<sha256>/`. Заміна наявного об’єкта вимкнена. Ключ доступу береться з чинного `LOTNEXO_SUPABASE_KEY`. У посиланні є лише короткочасний підпис Storage.

Перед виконанням потрібно звірити актуальні залишки **Storage**, **Egress** і **Cached Egress** у Supabase Usage. Скрипт отримує залишки в байтах, перевіряє сертифікат APK і враховує одне контрольне та одне власницьке завантаження. Подальші завантаження також споживають квоту. Посилання слід передавати лише власнику.

```bash
python deploy/p115/apk_download.py LOTNEXO-P115-debug.apk \
  --apksigner /path/to/apksigner \
  --storage-remaining "$confirmed_storage_bytes" \
  --egress-remaining "$confirmed_egress_bytes" \
  --cached-egress-remaining "$confirmed_cached_egress_bytes"
```

Скрипт звіряє відповідь HTTPS без службового ключа. Потрібні код 200, MIME APK, `Content-Disposition: attachment`, точна довжина і SHA-256. URL чинний до однієї години. Для нового випуску використовується APK, підписаний тим самим тестовим сертифікатом. Для поновлення доступу можна знову виконати скрипт після звірки квот.
