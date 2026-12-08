#!/usr/bin/env python3
import json
import os
import time
import urllib.parse
import httpx

BASE_URL = os.getenv("API_BASE_URL", "http://127.0.0.1:8000")


def main():
    print("==================================================================")
    print(" СПРИНТ 8: ИНТЕГРАЦИОННЫЕ ТЕСТЫ ЕДИНОЙ СИСТЕМЫ И OPENAPI")
    print("==================================================================")

    with httpx.Client(base_url=BASE_URL, timeout=10.0) as client:
        r = client.get("/health")
        assert r.status_code == 200, f"Health check failed: {r.text}"
        h = r.json()
        print(f"[1/10] Health Check: {h}")
        assert h["status"] == "healthy" and h["postgres"] == "up" and h["mongodb"] == "up" and h["redis"] == "up"

        spec_resp = client.get("/openapi.json")
        assert spec_resp.status_code == 200
        spec = spec_resp.json()
        with open("openapi.json", "w", encoding="utf-8") as f:
            json.dump(spec, f, ensure_ascii=False, indent=2)
        expected_paths = [
            "/api/v1/articles/publish",
            "/api/v1/articles/{legacy_id}/view",
            "/api/v1/articles/{legacy_id}/comments",
            "/api/v1/articles/{legacy_id}/status",
            "/api/v1/feeds/category/{category_id}/top",
            "/api/v1/analytics/sources/{source_id}",
            "/api/v1/analytics/trending",
            "/api/v1/analytics/dashboard/{legacy_id}",
        ]
        for p in expected_paths:
            assert p in spec["paths"], f"Endpoint {p} missing from OpenAPI!"
        print(f"[2/10] OpenAPI 3.x экспортирован в openapi.json ({len(spec['paths'])} endpoints)")

        bad_resp = client.post(
            "/api/v1/articles/publish",
            headers={"X-Correlation-ID": "test-corr-validation-422"},
            json={"source_id": 1, "category_id": 5, "title": "Ab", "external_url": "ftp://invalid"},
        )
        assert bad_resp.status_code == 422
        err_body = bad_resp.json()
        assert err_body["error"]["code"] == "VALIDATION_ERROR"
        assert err_body["error"]["correlation_id"] == "test-corr-validation-422"
        assert bad_resp.headers.get("X-Correlation-ID") == "test-corr-validation-422"

        nf_resp = client.get("/api/v1/analytics/dashboard/999999999")
        assert nf_resp.status_code == 404
        assert nf_resp.json()["error"]["code"] == "NOT_FOUND"
        print("[3/10] Валидация Pydantic и единый формат ошибок (+ Correlation-ID): OK")

        unique_url = f"https://news.example.com/sprint8/{int(time.time() * 1000)}"
        pub_payload = {
            "source_id": 1,
            "category_id": 5,
            "title": "Полиглотная архитектура: PostgreSQL + MongoDB + Redis Sentinel",
            "summary": "Автоматический интеграционный тест публикации с Transactional Outbox.",
            "external_url": unique_url,
            "tags": ["redis", "mongodb", "postgresql"],
        }
        pub1 = client.post("/api/v1/articles/publish", json=pub_payload)
        assert pub1.status_code == 200, f"Publish failed: {pub1.text}"
        p1_data = pub1.json()
        assert p1_data["duplicate_url_detected"] is False
        assert p1_data["mongodb_synced"] is True
        assert p1_data["outbox_event_id"] > 0
        legacy_id = p1_data["legacy_id"]

        pub2 = client.post("/api/v1/articles/publish", json=pub_payload)
        assert pub2.status_code == 200
        assert pub2.json()["duplicate_url_detected"] is True
        print(f"[4/10] POST /articles/publish (PG+Outbox+Mongo+Redis URL Dedup): legacy_id={legacy_id}, dedup=True")

        feed_miss = client.get("/api/v1/feeds/category/5/top")
        assert feed_miss.status_code == 200
        assert feed_miss.headers.get("X-Cache") in ("MISS", "HIT-AFTER-WAIT")
        feed_hit = client.get("/api/v1/feeds/category/5/top")
        assert feed_hit.status_code == 200
        assert feed_hit.headers.get("X-Cache") == "HIT"
        print(
            f"[5/10] Cache-Aside GET /feeds/category/5/top: MISS ({feed_miss.json()['latency_ms']}ms) -> HIT ({feed_hit.json()['latency_ms']}ms)"
        )

        v1 = client.post(f"/api/v1/articles/{legacy_id}/view", json={"user_id": 5001})
        assert v1.status_code == 200 and v1.json()["unique_view_recorded"] is True
        v1_dup = client.post(f"/api/v1/articles/{legacy_id}/view", json={"user_id": 5001})
        assert v1_dup.status_code == 200 and v1_dup.json()["unique_view_recorded"] is False
        assert v1_dup.json()["views_count"] == v1.json()["views_count"]
        v2 = client.post(f"/api/v1/articles/{legacy_id}/view", json={"user_id": 5002})
        assert v2.status_code == 200 and v2.json()["views_count"] == v1.json()["views_count"] + 1
        print(f"[6/10] POST /articles/{legacy_id}/view (Lua atomic SET+INCR+ZSET): unique & dedup verified")

        rl_uid = int(time.time()) % 100000 + 10000
        for idx in range(5):
            cr = client.post(
                f"/api/v1/articles/{legacy_id}/comments",
                json={"user_id": rl_uid, "author_name": "Тестер", "content": f"Комментарий #{idx + 1}"},
            )
            assert cr.status_code == 200, f"Comment failed: {cr.text}"
        cr_blocked = client.post(
            f"/api/v1/articles/{legacy_id}/comments",
            json={"user_id": rl_uid, "author_name": "Спамер", "content": "Комментарий #6"},
        )
        assert cr_blocked.status_code == 429
        assert cr_blocked.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"
        print(f"[7/10] POST /articles/{legacy_id}/comments (Redis Lua Rate Limit 5/min -> 429): OK")

        st_upd = client.patch(f"/api/v1/articles/{legacy_id}/status", json={"status": "archived"})
        assert st_upd.status_code == 200 and st_upd.json()["cache_invalidated"] is True
        client.patch(f"/api/v1/articles/{legacy_id}/status", json={"status": "active"})
        feed_after_inv = client.get("/api/v1/feeds/category/5/top")
        assert feed_after_inv.headers.get("X-Cache") in ("MISS", "HIT-AFTER-WAIT")
        print(f"[8/10] PATCH /articles/{legacy_id}/status (PG+Outbox+Mongo + Cache Invalidation): OK")

        src1 = client.get("/api/v1/analytics/sources/1")
        src2 = client.get("/api/v1/analytics/sources/1")
        assert src1.status_code == 200 and src2.headers.get("X-Cache") == "HIT"
        tr = client.get("/api/v1/analytics/trending?limit=10")
        assert tr.status_code == 200 and len(tr.json()["items"]) > 0
        dash = client.get(f"/api/v1/analytics/dashboard/{legacy_id}")
        assert dash.status_code == 200
        d_json = dash.json()
        assert d_json["legacy_id"] == legacy_id and len(d_json["mongo_recent_comments"]) > 0
        print(f"[9/10] Analytics Endpoints (Sources report, Trending ZSET, 3-DB Dashboard): OK")

        m_resp = client.get("/api/v1/observability/metrics")
        assert m_resp.status_code == 200
        print(f"[10/10] Observability Metrics: {m_resp.json()}")

    print("==================================================================")
    print(" ВСЕ ИНТЕГРАЦИОННЫЕ ТЕСТЫ УСПЕШНО ПРОЙДЕНЫ!")
    print("==================================================================")


if __name__ == "__main__":
    main()
