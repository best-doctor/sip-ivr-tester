# sip-ivr-tester

Автоматическая проверка голосовых меню IVR реальными SIP-звонками. В терминале
можно наблюдать подключение и видеть текст приветствия по мере распознавания.
Для фоновых проверок есть резервные маршруты и метрики Prometheus.

## Запуск

Нужны Python 3.14, PDM, установленный `pjsua` в PATH и SIP-учётки с правом исходящих звонков.

```sh
make install
```

Скопируйте [шаблон провайдера](config/provider.example.conf) для каждой учётки. Храните заполненные конфиги с правами `600`. Укажите в команде путь к каждому конфигу и номер в формате набора его провайдера.

```sh
pdm run probe \
  --route /etc/voip-probe/provider-a.conf 'sip:+79990000000@sip-a.example.org' \
  --route /etc/voip-probe/provider-b.conf 'sip:+79990000000@sip-b.example.org'
```

```sh
umask 077
cp config/provider.example.conf config/provider.conf
# Заполните SIP-реквизиты в config/provider.conf перед запуском.
pdm run probe --route config/provider.conf 'sip:+12025550123@sip.example.org'
```

По умолчанию запись отключена. При SIP `180 Ringing` клиент сразу отменяет вызов и скрипт возвращает `ringing`. Если АТС успела ответить, скрипт завершает вызов с результатом `answered_before_cancel`. Оба результата означают, что маршрут доступен и проверка завершилась с кодом `0`. При автоответе оператор может учесть соединение в детализации.

Для записи приветствия добавьте `--record`. По умолчанию `pjsua` завершает вызов через 10 секунд после ответа. Лимит задаётся через `--record-seconds`. Если удалённая сторона завершит вызов раньше, запись будет короче. WAV сохраняется в `recordings/`, путь есть в поле `recording` результата. Каталог можно задать через `--record-dir`. Если звонок принят, но файл не содержит аудиоданных, утилита сообщает `recording_failed` и пробует следующий маршрут.

## Проверка текста IVR и распознавание записей

```sh
pdm install -G stt
pdm run probe --live --record-seconds 45 --route config/provider.conf 'sip:+12025550123@sip.example.org'
pdm run probe --require-text --route config/provider.conf 'sip:+12025550123@sip.example.org'
pdm run probe --language en --expect-text 'welcome to support' \
  --route config/provider.conf 'sip:+12025550123@sip.example.org'
pdm run transcribe recordings/call.wav
```

`--live` показывает SIP-этапы и обновляет промежуточный текст в терминале до окончания вызова.
Звук поступает локальному Vosk из временного WAV по мере записи. Добавьте `--record`, чтобы сохранить WAV.
Итог live-проверки выводится в журнал. Для строки JSON в stdout добавьте `--json`.

`--require-text` требует, чтобы в записи распозналось хотя бы одно слово.
`--expect-text` ищет целую фразу, игнорируя регистр, пунктуацию и отличие `е` от `ё`.
Оба флага включают захват звука. Если текста нет, результат `text_missing`, если фраза отличается —
`text_mismatch`. В обычном режиме файл сохраняется для разбора. В live-режиме файл сохраняется
при явном `--record`. При наличии резервного маршрута утилита попробует следующий.

По умолчанию используется русская модель Vosk Small (`--language ru`). Vosk скачивает
модель при первом запуске для выбранного языка, затем распознаёт аудио локально.
Команда принимает монофонический PCM WAV с глубиной 16 бит и выводит текст в stdout.
Распакованные модели можно положить в `models/` или указать их каталог в `VOSK_MODEL_PATH`.

## Настройки и логи

`CALL_TESTER_TIMEOUT` задаёт тайм-аут каждого SIP-этапа (30 секунд),
`CALL_TESTER_RECORD_SECONDS` — лимит записи после ответа (10 секунд),
`CALL_TESTER_RECORD_DIR` — каталог записей (`recordings`),
`CALL_TESTER_LANGUAGE` — язык распознавания (`ru` или `en`, по умолчанию `ru`).
Аргументы командной строки имеют приоритет над переменными окружения.
`CALL_TESTER_LOG_LEVEL` задаёт уровень логов (`INFO` по умолчанию).
Логи идут в stderr и подсвечиваются в терминале. Обычный `probe` и `probe --live --json`
пишут результат в stdout в формате JSON. Команда `transcribe` пишет распознанный текст в stdout.

## Docker

```sh
docker build -t sip-ivr-tester .
docker run --rm sip-ivr-tester
```

Образ включает `pjsua` и клиент Pushgateway. Для образа с распознаванием укажите
`docker build --build-arg WITH_STT=1 -t sip-ivr-tester-stt .`. Для распознавания записи:

```sh
docker run --rm --user "$(id -u):$(id -g)" \
  -v "$PWD/recordings:/recordings:ro" \
  -v "$PWD/models:/models:ro" -e VOSK_MODEL_PATH=/models \
  sip-ivr-tester-stt scripts/transcribe.py /recordings/call.wav
```

В `models/` должны лежать распакованные каталоги моделей Vosk Small. При публикации образов
в GHCR базовый вариант получает тег `latest`, а вариант с распознаванием — `latest-stt`.

## Проверки по расписанию и алерты

![Планировщик запускает sip-ivr-tester. Результат SIP-проверки передаётся через Pushgateway и Prometheus в Alertmanager.](docs/alerting-flow.svg)

Планировщик запускает ту же команду `probe` с SIP-конфигом и URI назначения. Для проверки IVR
передайте `--require-text` или `--expect-text` и используйте образ с распознаванием.
Подключите Pushgateway параметром `--pushgateway-url` или переменной окружения.
Пример разовой проверки в контейнере:

```sh
docker run --rm --user "$(id -u):$(id -g)" \
  -v "$PWD/config/provider.conf:/run/sip.conf:ro" \
  -e CALL_TESTER_PUSHGATEWAY_URL -e CALL_TESTER_METRICS_CHECK \
  sip-ivr-tester scripts/sip_probe.py --route /run/sip.conf 'sip:+12025550123@sip.example.org'
```

| Переменная | Значение |
| --- | --- |
| `CALL_TESTER_PUSHGATEWAY_URL` | URL Pushgateway, доступный из окружения запуска. |
| `CALL_TESTER_METRICS_CHECK` | Стабильное имя проверки, например `ivr-main`. Для разных проверок задайте разные имена. |
| `CALL_TESTER_PUSHGATEWAY_USERNAME`, `CALL_TESTER_PUSHGATEWAY_PASSWORD` | Опциональные реквизиты HTTP Basic Auth для Pushgateway. |

Для локальной установки клиента используйте `pdm install -G metrics`. Утилита публикует
результат и при неудачной проверке. Коды выхода: `0` — успех, `1` — проверка провалена
на всех маршрутах, `2` — ошибка запуска или отправки метрик.

В Prometheus настройте опрос Pushgateway с `honor_labels: true`. Для расписания раз в минуту
можно использовать такие выражения алертов, подставив своё имя проверки:

```promql
call_tester_dial_success{job="call-tester", check="ivr-main"} == 0
```

```promql
call_tester_ivr_success{job="call-tester", check="ivr-main"} == 0
and on (job, check) call_tester_dial_success{job="call-tester", check="ivr-main"} == 1
```

```promql
(time() - call_tester_probe_last_completed_timestamp_seconds{job="call-tester", check="ivr-main"} > 180)
or absent(call_tester_probe_last_completed_timestamp_seconds{job="call-tester", check="ivr-main"})
```

Первый алерт показывает сбой дозвона, второй — сбой проверки IVR при доступном номере.
Метрика `call_tester_ivr_success` появляется только при проверке текста. Третий алерт
срабатывает, если три минуты не было свежего результата или метрика отсутствует.
Для `absent` можно задать период ожидания через `for`.

## Тесты

```sh
make check
```

Тесты используют имитацию консольного клиента и выполняются без SIP-учёток.

`make test` запускает только тесты. `make check` также проверяет актуальность `pdm.lock`.

Звонок можно запустить через Makefile:

```sh
make probe ARGS="--route config/provider.conf 'sip:+12025550123@sip.example.org'"
```

## Лицензия

Код проекта распространяется по [MIT](LICENSE). Образ также содержит `pjsua`
из [PJSIP](https://github.com/pjsip/pjproject), распространяемый по GNU GPL 2.0 или более
поздней версии. Соответствующий архив исходников лежит в образе по пути
`/usr/share/sip-ivr-tester/pjproject-source.tar.gz`.
