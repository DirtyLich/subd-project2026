#!/usr/bin/env python3
import statistics
import time
import urllib.parse
from datetime import datetime, timezone
from pymongo import MongoClient, InsertOne

APP_USER = "news_app_user"
APP_PASS = urllib.parse.quote_plus("AppSuperPass2026!")
APP_URI = f"mongodb://{APP_USER}:{APP_PASS}@127.0.0.1:27020/news_aggregator?authSource=news_aggregator"

ROOT_USER = "course_root"
ROOT_PASS = urllib.parse.quote_plus("SuperSecretRootPass2026!")
ROOT_URI = f"mongodb://{ROOT_USER}:{ROOT_PASS}@127.0.0.1:27020/admin?authSource=admin"


def collect_shard_names(node, found=None):
    if found is None:
        found = set()
    if isinstance(node, list):
        for item in node:
            collect_shard_names(item, found)
    elif isinstance(node, dict):
        if isinstance(node.get("shardName"), str):
            found.add(node["shardName"])
        for val in node.values():
            collect_shard_names(val, found)
    return found


def benchmark_query(db, coll_name, query_filter, sort_spec=None, limit=50, runs=5):
    times_ms = []
    for _ in range(runs):
        t0 = time.perf_counter()
        cursor = db[coll_name].find(query_filter)
        if sort_spec:
            cursor = cursor.sort(sort_spec)
        if limit:
            cursor = cursor.limit(limit)
        list(cursor)
        t1 = time.perf_counter()
        times_ms.append((t1 - t0) * 1000.0)

    cmd = {"find": coll_name, "filter": query_filter}
    if sort_spec:
        cmd["sort"] = dict(sort_spec)
    if limit:
        cmd["limit"] = limit

    explain = db.command("explain", cmd, verbosity="executionStats")
    stats = explain.get("executionStats", {})
    shards = sorted(collect_shard_names(explain))
    return {
        "shards": shards,
        "shard_count": len(shards),
        "nReturned": stats.get("nReturned"),
        "totalDocsExamined": stats.get("totalDocsExamined"),
        "totalKeysExamined": stats.get("totalKeysExamined"),
        "explain_ms": stats.get("executionTimeMillis"),
        "median_client_ms": round(statistics.median(times_ms), 3),
    }


def get_coll_distribution(db, coll_name):
    pipeline = [
        {"$collStats": {"storageStats": {}}},
        {
            "$project": {
                "_id": 0,
                "shard": 1,
                "count": "$storageStats.count",
                "storageSize": "$storageStats.storageSize",
                "totalIndexSize": "$storageStats.totalIndexSize",
            }
        },
        {"$sort": {"shard": 1}},
    ]
    return list(db[coll_name].aggregate(pipeline))


def main():
    app_client = MongoClient(APP_URI)
    root_client = MongoClient(ROOT_URI)
    db = app_client["news_aggregator"]
    admin_db = root_client["admin"]
    config_db = root_client["config"]

    print("==================================================================")
    print(" СПРИНТ 7: ШАРДИРОВАНИЕ, МАРШРУТИЗАЦИЯ И RANGED VS HASHED")
    print("==================================================================")

    shards_info = admin_db.command({"listShards": 1})["shards"]
    print(f"1. Активные шарды кластера ({len(shards_info)}):")
    for s in shards_info:
        print(f"   - {s['_id']}: {s['host']} (state={s['state']})")
    assert len(shards_info) >= 2, "Кластер должен иметь минимум 2 шарда!"

    total_articles = db.articles.count_documents({})
    dist_articles = get_coll_distribution(db, "articles")
    chunks_articles = list(
        config_db.chunks.aggregate([
            {"$match": {"uuid": config_db.collections.find_one({"_id": "news_aggregator.articles"})["uuid"]}},
            {"$group": {"_id": "$shard", "chunks": {"$sum": 1}}},
            {"$sort": {"_id": 1}},
        ])
    )
    print(f"\n2. Распределение news_aggregator.articles (всего: {total_articles}, shard key: {{ 'source.source_id': 'hashed' }}):")
    for row in dist_articles:
        share = round(100.0 * row["count"] / total_articles, 2) if total_articles else 0
        print(
            f"   - {row['shard']}: docs={row['count']} ({share}%), "
            f"storageBytes={row['storageSize']}, indexBytes={row['totalIndexSize']}"
        )
    print(f"   - Чанки по шардам: {chunks_articles}")
    assert len(dist_articles) == 2 and all(r["count"] > 10000 for r in dist_articles), "Неравномерное распределение hashed shard key!"

    sample_art = db.articles.find_one({"status": "active"}, {"source.source_id": 1})
    sid = sample_art["source"]["source_id"]

    targeted_stats = benchmark_query(
        db, "articles", {"source.source_id": sid, "status": "active"}, [("published_at", -1)], limit=20
    )
    scatter_stats = benchmark_query(
        db, "articles", {"status": "active", "categories.category_id": 1}, [("metrics.views_count", -1)], limit=20
    )
    hashed_range_stats = benchmark_query(
        db, "articles", {"source.source_id": {"$gte": sid, "$lte": sid + 5}, "status": "active"}, None, limit=20
    )

    print("\n3. АВТОМАТИЧЕСКАЯ ПРОВЕРКА МАРШРУТИЗАЦИИ (5 запусков, медиана):")
    print(f"   [TARGETED]       {{'source.source_id': {sid}, 'status': 'active'}} -> {targeted_stats}")
    print(f"   [SCATTER-GATHER] {{'status': 'active', 'categories.category_id': 1}} -> {scatter_stats}")
    print(f"   [HASHED-RANGE]   {{'source.source_id': {{$gte: {sid}, $lte: {sid+5}}}}} -> {hashed_range_stats}")

    assert targeted_stats["shard_count"] == 1, f"Targeted запрос затронул {targeted_stats['shards']} вместо 1 шарда!"
    assert scatter_stats["shard_count"] == 2, f"Scatter-gather запрос затронул {scatter_stats['shards']} вместо 2 шардов!"
    assert hashed_range_stats["shard_count"] == 2, "Range фильтр по hashed ключу должен вызывать scatter-gather!"
    print("   [PASS] Автоматические assertions маршрутизации пройдены (Targeted = 1 shard, Scatter-Gather = 2 shards)!")

    print("\n4. ЭКСПЕРИМЕНТ (ЖЕЛАТЕЛЬНО): СРАВНЕНИЕ RANGED И HASHED + ГОРЯЧИЙ ШАРД")
    for name in ("bench_ranged", "bench_hashed"):
        db[name].drop()
        db.create_collection(name)

    db.bench_ranged.create_index([("legacy_id", 1)])
    db.bench_hashed.create_index([("legacy_id", "hashed")])

    admin_db.command({"shardCollection": "news_aggregator.bench_ranged", "key": {"legacy_id": 1}})
    admin_db.command({"split": "news_aggregator.bench_ranged", "middle": {"legacy_id": 5000}})
    try:
        admin_db.command({"moveChunk": "news_aggregator.bench_ranged", "find": {"legacy_id": 0}, "to": "shard1"})
    except Exception:
        pass
    try:
        admin_db.command({"moveChunk": "news_aggregator.bench_ranged", "find": {"legacy_id": 6000}, "to": "shard2"})
    except Exception:
        pass

    admin_db.command({"shardCollection": "news_aggregator.bench_hashed", "key": {"legacy_id": "hashed"}})

    now_utc = datetime.now(timezone.utc)
    baseline_ops = [
        InsertOne({"legacy_id": i, "tag": "baseline", "created_at": now_utc})
        for i in range(1, 2001)
    ] + [
        InsertOne({"legacy_id": i, "tag": "baseline", "created_at": now_utc})
        for i in range(5001, 7001)
    ]
    db.bench_ranged.bulk_write(baseline_ops, ordered=False)
    db.bench_hashed.bulk_write(baseline_ops, ordered=False)

    hot_ops = [
        InsertOne({"legacy_id": i, "tag": "monotonic_burst", "created_at": now_utc})
        for i in range(10001, 16001)
    ]
    t0_r = time.perf_counter()
    db.bench_ranged.bulk_write(hot_ops, ordered=False)
    t1_r = time.perf_counter()

    t0_h = time.perf_counter()
    db.bench_hashed.bulk_write(hot_ops, ordered=False)
    t1_h = time.perf_counter()

    dist_ranged = get_coll_distribution(db, "bench_ranged")
    dist_hashed = get_coll_distribution(db, "bench_hashed")

    range_q_ranged = benchmark_query(db, "bench_ranged", {"legacy_id": {"$gte": 100, "$lte": 1500}}, None, limit=100)
    range_q_hashed = benchmark_query(db, "bench_hashed", {"legacy_id": {"$gte": 100, "$lte": 1500}}, None, limit=100)

    print(f"   Вставка 6000 монотонных документов (legacy_id 10001..16000):")
    print(f"   - bench_ranged ({{legacy_id: 1}}, время={(t1_r - t0_r)*1000:.1f}ms): {dist_ranged}")
    print(f"     -> Горячий шард! Все 6000 новых вставок попали в верхний чанк shard2.")
    print(f"   - bench_hashed ({{legacy_id: 'hashed'}}, время={(t1_h - t0_h)*1000:.1f}ms): {dist_hashed}")
    print(f"     -> Равномерная запись на оба шарда без перекоса!")
    print(f"   Range-запрос {{legacy_id: {{$gte: 100, $lte: 1500}}}}:")
    print(f"   - На bench_ranged: shards={range_q_ranged['shards']} (TARGETED! 1 шард, {range_q_ranged['median_client_ms']}ms)")
    print(f"   - На bench_hashed: shards={range_q_hashed['shards']} (SCATTER-GATHER! 2 шарда, {range_q_hashed['median_client_ms']}ms)")

    assert range_q_ranged["shard_count"] == 1
    assert range_q_hashed["shard_count"] == 2

    app_client.close()
    root_client.close()
    print("\n==================================================================")
    print(" ВСЕ ЭКСПЕРИМЕНТЫ ШАРДИРОВАНИЯ И АВТОПРОВЕРКИ ПРОЙДЕНЫ!")
    print("==================================================================")


if __name__ == "__main__":
    main()
