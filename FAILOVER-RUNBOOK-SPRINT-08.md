# Итоговый отчёт по производительности, отказам и демонстрации (Спринт 8)

## 1. Замеры производительности кэша и защиты от Cache Stampede

Результаты получены автоматически через `scripts/sprint8_integration_tests.py` и `scripts/sprint8_load_and_resilience.py`:

| Сценарий | Результат / Статус | Замер времени / Метрики | Вывод |
|---|---|---|---|
| **Cache MISS (`GET /feeds/category/5/top`)** | HTTP 200, `X-Cache: MISS` | `20.85 ms` (среднее `14.925 ms`) | Первый запрос идёт к шардированному `mongos`, сериализует 20 топ-статей и кладёт в Redis |
| **Cache HIT (`GET /feeds/category/5/top`)** | HTTP 200, `X-Cache: HIT` | `1.537 ms` (среднее `1.499 ms`) | **Ускорение чтения в ~10–13 раз** за счёт выдачи из RAM без нагрузки на MongoDB |
| **Cache Stampede (40 конкурентных запросов)** | HTTP 200 (40/40) | `92.4 ms` всего;<br>`MISS: 1`, `HIT: 39` | Мьютекс `SET lock:cache:... NX EX 5` пропустил в MongoDB строго **1 запрос** из 40 |
| **Rate Limiter (`POST /comments`)** | 1..5 $\to$ 200 OK; 6-й $\to$ **429** | `RATE_LIMIT_EXCEEDED` в едином формате | Lua-скрипт отсекает спам без обращения к MongoDB |

---

## 2. Матрица сценариев отказов (проверено автотестами)

| Сценарий отказа | Как имитируется | Ожидаемое и проверенное поведение системы | Результат теста |
|---|---|---|---|
| **1. Перезапуск Redis Master (`AOF Recovery`)** | `docker restart redis_master` | Redis сохраняет данные в AOF (`appendonlydir`), после рестарта `STRING` и `ZSET` полностью восстанавливаются | **PASS** (100% восстановлено) |
| **2. Падение мастера Redis (`Sentinel Failover`)** | `docker stop redis_master` | 3 узла Sentinel (`quorum 2`) за ~3–6 сек фиксируют `SDOWN/ODOWN` и автоматически переключают `mymaster` на `redis-replica`. FastAPI продолжает читать/писать через `Sentinel` без рестарта API | **PASS** |
| **3. Полная недоступность Redis (`Graceful Degradation`)** | `docker stop redis_master redis_replica` | Кэшированные ленты (`/feeds/...`), тренды (`/analytics/trending`) и дашборд прозрачно переключаются на MongoDB (`X-Cache: BYPASS-FALLBACK`, `storage_mode: mongodb_fallback`), `/health` сообщает `degraded` без ошибок `500` | **PASS** |
| **4. Некорректный ввод клиента** | Короткий заголовок / неверный URL | Pydantic отклоняет запрос с `422 VALIDATION_ERROR` в единой структуре JSON с `correlation_id` | **PASS** |

---

## 3. Инструкция демонстрации и команды

```bash
# 1. Проверка статуса всех контейнеров (PG + Mongo Sharded + Redis HA + API)
docker ps --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"

# 2. Запуск всех интеграционных HTTP-тестов (10 проверок + экспорт openapi.json)
.venv/bin/python3 scripts/sprint8_integration_tests.py

# 3. Автоматизированный тест ACL, AOF-рестарта, 40-потокового Cache Stampede, полного отказа Redis и Sentinel Failover
.venv/bin/python3 scripts/sprint8_load_and_resilience.py

# 4. Проверка структурированных JSON-логов с correlation_id в API
docker logs --tail 15 sprint08_api

# 5. Открыть интерактивную документацию Swagger OpenAPI в браузере
# http://127.0.0.1:8000/docs
```
