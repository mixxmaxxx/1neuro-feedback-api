# 1Neuro Feedback API v2 (Flask для Layero)

Лёгкий сервер без базы данных: принимает заявки с вашей тёмной формы на `1neuro.ru` (блок на странице, окно «Обсудить задачу» и летающий робот) и отправляет их **одновременно во все настроенные каналы**:

1. **SMTP-почта** (порты `465` SSL / `587` STARTTLS — работают на Layero; порт `25` заблокирован).
2. **MAX Bot API** (`https://platform-api2.max.ru/messages`, необязательно).
3. **Telegram Bot API** (`https://api.telegram.org`, необязательно — таймаут 5 сек, чтобы возможная блокировка Telegram из РФ не мешала доставке на почту или в MAX).

Достаточно включить **хотя бы один** канал: если, например, настроены SMTP и Telegram, а Telegram не ответил из-за блокировки, письмо всё равно уйдёт и посетитель получит статус «Заявка принята!».

## 1. Деплой на Layero
1. Распакуйте архив и загрузите файлы в отдельный репозиторий (или деплойте через `npx layero@latest deploy`).
2. Создайте проект на Layero (Python / Dockerfile подхватываются автоматически).
3. В **Переменные окружения** добавьте значения из `.env.example`:
   - для почты: `SMTP_HOST`, `SMTP_PORT` (`465` или `587`), `SMTP_USER`, `SMTP_PASSWORD` (пароль приложения!), при желании `SMTP_TO`;
   - при наличии токена MAX (из `business.max.ru`): `MAX_BOT_TOKEN` и `MAX_USER_ID` (или `MAX_CHAT_ID`);
   - при желании дублировать в Telegram: `TELEGRAM_BOT_TOKEN` и `TELEGRAM_CHAT_ID`;
   - `ALLOWED_ORIGINS=https://1neuro.ru,https://www.1neuro.ru`.
4. Откройте `https://<ваш-адрес>/health` — должен вернуться JSON:
   ```json
   { "ok": true, "configured": true, "channels": { "smtp": true, "max": false, "telegram": true } }
   ```
   > Секреты и email в `/health` никогда не выводятся.

> **Важно по SMTP (2026):**
> - **Mail.ru** с 12 июня 2026 и **Яндекс Почта** с 29 июня 2026 закрыли бесплатный доступ по IMAP/SMTP/POP3 — нужен тариф **Mail Space** / **Яндекс 360** либо корпоративная почта на своём домене с SMTP.
> - Для Яндекса (`smtp.yandex.ru:465`) используйте **пароль приложения**, а не основной пароль от аккаунта; `SMTP_FROM` должен совпадать с `SMTP_USER`.
> - Для **MAX** при ошибке SSL/TLS скачайте корневой сертификат Минцифры с `https://www.gosuslugi.ru/crt` и подключите его через `Dockerfile` (строки закомментированы) или переменную `MAX_CA_BUNDLE`. Отключать проверку TLS нельзя.

## 2. Подключение к сайту `1neuro.ru`
В `index.html` (архив `1neuro-site-main-v9.zip`) укажите адрес вашего сервера без `/` на конце:
```js
const FEEDBACK_API_URL = 'https://feedback-api.1neuro.ru'; // или ваш адрес *.layero.app
```

## 3. Быстрый тест через curl
```bash
curl -X POST https://<ваш-адрес>/api/feedback   -H "Content-Type: application/json"   -d '{"source":"inline","contact":"test@example.com","name":"Тест","service":"Дашборды и автоматизация","message":"Проверка SMTP","consent":true,"website":""}'
```
Ожидаемый ответ: `{"delivered":["smtp"],"ok":true}`.

## Примечание про Gunicorn
В `Dockerfile` и `Procfile` задано `--workers 1 --threads 4 --timeout 45`, чтобы встроенный лимит антиспама (5 заявок за 10 минут с одного IP) работал корректно без Redis/базы данных.
