# Android-оболонка для приймання

Оболонка відкриває окремий тестовий HTTPS-сервіс. Підтримує вибір кількох фото з галереї й захоплення вихідного JPEG камерою. Файли тестового лота передаються прямо застосунку.

Потрібні JDK 17, Gradle 8.13, Android SDK Platform 36 та Build Tools 36.0.0. Цільовий API 36 відповідає чинній вимозі Google Play для нових публікацій. [Вимоги Google Play](https://support.google.com/googleplay/android-developer/answer/11926878)

```bash
gradle -p android -PvintageOrigin=https://vintage-ua-ebay-p094-test.onrender.com \
  :app:lintDebug :app:assembleDebug :app:bundleRelease
```

GitHub Actions зберігає APK для тестового встановлення й AAB. Debug APK підписаний тестовим ключем CI. Release AAB готується для окремого підпису власником ключем Google Play. Публікація в Play Console потребує приймання й окремого дозволу. Ключі підпису зберігаються поза Git.

## LOTNEXO P115

P115 використовує окрему HTTPS-адресу й форму входу власника.
Збірка P115 відкриває корінь тестового сервісу. Параметр
`vintageStartPath` за замовчуванням зберігає маршрут `/mobile` P094.

```bash
gradle -p android \
  -PvintageOrigin=https://lotnexo-p115-acceptance.onrender.com \
  -PvintageStartPath=/ :app:lintDebug :app:assembleRelease :app:bundleRelease
```

Збірки APK і AAB цього завдання непідписані. Для Android-встановлення чи публікації
застосовується окрема процедура підписання. На телефоні вебприймання P115
доступне у Chrome через наявну HTTPS-адресу сервісу.

Для тестового встановлення P115 використовуйте `:app:assembleDebug` разом із `:app:lintDebug`. Ручний workflow Android приймає `test_origin` і `start_path`. Для P115 шлях має бути `/`. Workflow перевіряє підпис debug APK, ідентифікатор пакета і мінімальний API перед збереженням артефакту.

Для оновлення власницького APK за сталою назвою запустіть `android/build-p115-test.sh OUTPUT_DIRECTORY` з чинним `ANDROID_USER_HOME`. Скрипт збирає APK, проганяє lint, звіряє сертифікат і замінює файл лише після успішної перевірки. Приватний debug-ключ лишається в каталозі Android. Під час автоматичної збірки P115 публічний GitHub зберігає контрольну суму та SHA ревізії в підсумку запуску. Власницький APK до загальнодоступних артефактів не додається.
