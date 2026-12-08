#!/usr/bin/env python3
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
import httpx
import redis
from redis.exceptions import ResponseError

BASE_URL = os.getenv("API_BASE_URL", "http://127.0.0.1:8000")
REDIS_MASTER_HOST = os.getenv("REDIS_HOST", "127.0.0.1")


def test_acl_and_aof_persistence():
    print("\n--- [ТЕСТ 1] Проверка Redis ACL (Least Privilege) и AOF после перезапуска ---")
    r_app = redis.Redis(
        host=REDIS_MASTER_HOST,
        port=6379,
        username="news_app",
        password="RedisAppPass2026!",
        decode_responses=True,
    )
    assert r_app.set("cache:aof_check", "persistent_payload_sprint08", ex=600) is True
    r_app.zadd("trending:articles:aof_check", {"101": 42})

    forbidden_blocked = 0
    for fn in (
        lambda: r_app.execute_command("FLUSHALL"),
        lambda: r_app.execute_command("CONFIG", "GET", "maxmemory"),
        lambda: r_app.execute_command("KEYS", "*"),
        lambda: r_app.set("unauthorized:prefix", "fail"),
    ):
        try:
            fn()
        except ResponseError:
            forbidden_blocked += 1
    assert forbidden_blocked == 4, f"ACL должен заблокировать 4 запрещённые команды, заблокировано {forbidden_blocked}"
    print("  [PASS] ACL news_app разрешил cache:/trending: и отклонил FLUSHALL/CONFIG/KEYS/чужой префикс")
    r_app.close()

    subprocess.run(["docker", "restart", "redis_master"], check=True, stdout=subprocess.DEVNULL)
    time.sleep(3)
    for _ in range(15):
        try:
            r_check = redis.Redis(
                host=REDIS_MASTER_HOST,
                port=6379,
                username="news_app",
                password="RedisAppPass2026!",
                decode_responses=True,
            )
            val = r_check.get("cache:aof_check")
            score = r_check.zscore("trending:articles:aof_check", "101")
            assert val == "persistent_payload_sprint08" and score == 42.0
            r_check.delete("cache:aof_check", "trending:articles:aof_check")
            r_check.close()
            print("  [PASS] После docker restart redis_master данные полностью восстановились из AOF!")
            return
        except Exception:
            time.sleep(1)
    raise AssertionError("Redis master не поднялся вовремя после рестарта")


def test_cache_stampede_protection():
    print("\n--- [ТЕСТ 2] Нагрузочный тест защиты от Cache Stampede (40 параллельных запросов) ---")
    r_admin = redis.Redis(
        host=REDIS_MASTER_HOST, port=6379, username="redis_admin", password="AdminSecretPass2026!", decode_responses=True
    )
    r_admin.delete("cache:feed:cat:3:top20", "lock:cache:feed:cat:3:top20")
    r_admin.close()

    with httpx.Client(base_url=BASE_URL, timeout=15.0) as client:
        before_m = client.get("/api/v1/observability/metrics").json()

        def hit_feed(_):
            resp = client.get("/api/v1/feeds/category/3/top")
            return resp.status_code, resp.headers.get("X-Cache")

        t0 = time.perf_counter()
        with ThreadPoolExecutor(max_workers=20) as pool:
            results = list(pool.map(hit_feed, range(40)))
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        after_m = client.get("/api/v1/observability/metrics").json()

    statuses = {}
    for code, xc in results:
        assert code == 200
        statuses[xc] = statuses.get(xc, 0) + 1

    new_misses = after_m["cache_misses"] - before_m["cache_misses"]
    new_waits = after_m["stampede_waits"] - before_m["stampede_waits"]
    print(f"  Результаты 40 конкурентных запросов за {elapsed_ms:.1f}ms: {statuses}")
    print(f"  Промахов в БД: {new_misses}, Stampede ожиданий по мьютексу: {new_waits}")
    assert new_misses <= 2, f"Слишком много запросов пробилось в БД при Stampede: {new_misses}"
    print("  [PASS] Защита от Cache Stampede подтверждена под конкурентной нагрузкой!")


def test_redis_total_outage_fallback():
    print("\n--- [ТЕСТ 3] Проверка поведения при полном отказе Redis (Graceful Fallback) ---")
    subprocess.run(["docker", "stop", "redis_master", "redis_replica"], check=True, stdout=subprocess.DEVNULL)
    time.sleep(2)

    with httpx.Client(base_url=BASE_URL, timeout=10.0) as client:
        f_resp = client.get("/api/v1/feeds/category/3/top")
        assert f_resp.status_code == 200
        assert f_resp.headers.get("X-Cache") == "BYPASS-FALLBACK"

        t_resp = client.get("/api/v1/analytics/trending?limit=5")
        assert t_resp.status_code == 200
        assert t_resp.json()["storage_mode"] == "mongodb_fallback"

        h_resp = client.get("/health")
        assert h_resp.status_code == 200 and h_resp.json()["status"] == "degraded" and h_resp.json()["redis"] == "down"
        print("  [PASS] При полном падении Redis: чтение лент и трендов переключилось на MongoDB без ошибок 500!")

    subprocess.run(["docker", "start", "redis_master", "redis_replica"], check=True, stdout=subprocess.DEVNULL)
    time.sleep(6)


def test_sentinel_auto_failover():
    print("\n--- [ТЕСТ 4] Восхитительно: Автоматическое переключение Redis Sentinel при отказе мастера ---")
    sent = redis.Redis(host="127.0.0.1", port=26379, decode_responses=True)
    initial_master = sent.execute_command("SENTINEL", "get-master-addr-by-name", "mymaster")
    print(f"  Начальный мастер по данным Sentinel: {initial_master}")

    t_stop = time.time()
    subprocess.run(["docker", "stop", "redis_master"], check=True, stdout=subprocess.DEVNULL)
    print("  [ACTION] Контейнер redis_master остановлен. Ожидание перевыборов Sentinel (down-after 3s)...")

    promoted = None
    for _ in range(20):
        time.sleep(1.0)
        try:
            addr = sent.execute_command("SENTINEL", "get-master-addr-by-name", "mymaster")
            if addr and addr[0] != initial_master[0]:
                promoted = addr
                break
        except Exception:
            pass

    assert promoted is not None, "Sentinel не переключил мастер на реплику!"
    failover_sec = time.time() - t_stop
    print(f"  [FAILOVER] Новый мастер выбран за {failover_sec:.2f}с: {promoted}")

    with httpx.Client(base_url=BASE_URL, timeout=10.0) as client:
        h = client.get("/health").json()
        assert h["redis"] == "up" and h["redis_role"] == "master", f"Приложение не переключилось на нового мастера: {h}"

        sample_art = client.get("/api/v1/feeds/category/3/top").json()["items"][0]["legacy_id"]
        v = client.post(f"/api/v1/articles/{sample_art}/view", json={"user_id": 99001})
        assert v.status_code == 200 and v.json()["storage_mode"] == "redis_lua_atomic"
        print(f"  [PASS] Приложение прозрачно работает с новым мастером {promoted}: GET/POST 200 OK!")

    subprocess.run(["docker", "start", "redis_master"], check=True, stdout=subprocess.DEVNULL)
    time.sleep(4)
    sent.close()


def main():
    print("==================================================================")
    print(" СПРИНТ 8: НАГРУЗКА, ACL/AOF, STAMPEDE И SENTINEL FAILOVER")
    print("==================================================================")
    test_acl_and_aof_persistence()
    test_cache_stampede_protection()
    test_redis_total_outage_fallback()
    test_sentinel_auto_failover()
    print("\n==================================================================")
    print(" ВСЕ ТЕСТЫ НАДЕЖНОСТИ, СТАМПИДА И SENTINEL УСПЕШНО ПРОЙДЕНЫ!")
    print("==================================================================")


if __name__ == "__main__":
    main()
