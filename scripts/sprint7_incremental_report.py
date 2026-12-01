#!/usr/bin/env python3
import sys
import urllib.parse
from datetime import datetime, timedelta, timezone
from pymongo import MongoClient

MONGO_USER = "news_app_user"
MONGO_PASS = urllib.parse.quote_plus("AppSuperPass2026!")
MONGO_URI = f"mongodb://{MONGO_USER}:{MONGO_PASS}@127.0.0.1:27020/news_aggregator?authSource=news_aggregator"


def build_incremental_match(dirty_keys):
    return {
        "$or": [
            {
                "source.source_id": k["source_id"],
                "categories.category_id": k["category_id"],
            }
            for k in dirty_keys
        ]
    }


def run_incremental_merge(db, dirty_keys):
    pipeline = [
        {
            "$match": {
                "status": {"$in": ["active", "archived"]},
                **build_incremental_match(dirty_keys),
            }
        },
        {"$unwind": "$categories"},
        {"$match": {"$or": [{"source.source_id": k["source_id"], "categories.category_id": k["category_id"]} for k in dirty_keys]}},
        {
            "$group": {
                "_id": {
                    "source_id": "$source.source_id",
                    "category_id": "$categories.category_id",
                },
                "source_name": {"$first": "$source.name"},
                "source_type": {"$first": "$source.type"},
                "category_name": {"$first": "$categories.name"},
                "articles_count": {"$sum": 1},
                "active_count": {"$sum": {"$cond": [{"$eq": ["$status", "active"]}, 1, 0]}},
                "total_views": {"$sum": "$metrics.views_count"},
                "avg_views": {"$avg": "$metrics.views_count"},
                "total_favorites": {"$sum": "$metrics.favorites_count"},
                "latest_published_at": {"$max": "$published_at"},
                "last_article_updated_at": {"$max": "$updated_at"},
            }
        },
        {
            "$project": {
                "_id": 1,
                "source_name": 1,
                "source_type": 1,
                "category_name": 1,
                "articles_count": 1,
                "active_count": 1,
                "total_views": 1,
                "avg_views": {"$round": ["$avg_views", 2]},
                "total_favorites": 1,
                "latest_published_at": 1,
                "last_article_updated_at": 1,
                "materialized_at": "$$NOW",
            }
        },
        {
            "$merge": {
                "into": "report_source_category",
                "on": "_id",
                "whenMatched": "replace",
                "whenNotMatched": "insert",
            }
        },
    ]
    list(db.articles.aggregate(pipeline))


def main():
    client = MongoClient(MONGO_URI)
    db = client["news_aggregator"]

    print("==================================================================")
    print(" СПРИНТ 7: ИНКРЕМЕНТАЛЬНОЕ ОБНОВЛЕНИЕ ОТЧЁТА С WATERMARK ($merge)")
    print("==================================================================")

    meta = db.report_sync_metadata.find_one({"report_name": "report_source_category"})
    assert meta is not None, "Сначала запустите scripts/sprint7_aggregations.py!"
    watermark = meta["last_aggregated_at"]
    print(f"1. Текущий watermark отчёта: {watermark}")

    target_article = db.articles.find_one({"status": "active", "legacy_id": {"$lte": 50000}})
    assert target_article is not None
    target_source_id = target_article["source"]["source_id"]
    target_cat_id = target_article["categories"][0]["category_id"]
    target_key = {"source_id": target_source_id, "category_id": target_cat_id}

    before_report = db.report_source_category.find_one({"_id": target_key})
    before_views = before_report["total_views"]
    total_groups_before = db.report_source_category.count_documents({})
    print(f"2. Снимок группы {target_key} ДО изменения: total_views={before_views}, всего групп={total_groups_before}")

    new_updated_at = datetime.now(timezone.utc) + timedelta(seconds=1)
    delta_views = 100
    db.articles.update_one(
        {"source.source_id": target_source_id, "legacy_id": target_article["legacy_id"]},
        {"$inc": {"metrics.views_count": delta_views}, "$set": {"updated_at": new_updated_at}},
    )
    print(f"3. Внесено изменение в статью legacy_id={target_article['legacy_id']}: +{delta_views} просмотров (updated_at > watermark)")

    dirty_pipeline = [
        {"$match": {"updated_at": {"$gt": watermark}}},
        {"$unwind": "$categories"},
        {"$group": {"_id": {"source_id": "$source.source_id", "category_id": "$categories.category_id"}}},
    ]
    dirty_keys = [d["_id"] for d in db.articles.aggregate(dirty_pipeline)]
    assert target_key in dirty_keys, "Затронутая пара (source_id, category_id) не найдена по watermark!"
    print(f"4. Найдено изменённых групп после watermark: {len(dirty_keys)} -> {dirty_keys}")

    run_incremental_merge(db, dirty_keys)
    after_run1 = db.report_source_category.find_one({"_id": target_key})
    total_groups_run1 = db.report_source_category.count_documents({})
    assert after_run1["total_views"] == before_views + delta_views
    assert total_groups_run1 == total_groups_before
    print(f"5. Запуск #1 инкрементального $merge: total_views={after_run1['total_views']} (ожидалось: {before_views + delta_views})")

    run_incremental_merge(db, dirty_keys)
    after_run2 = db.report_source_category.find_one({"_id": target_key})
    total_groups_run2 = db.report_source_category.count_documents({})
    assert after_run2["total_views"] == after_run1["total_views"], "Повторный запуск исказил сумму!"
    assert total_groups_run2 == total_groups_run1, "Повторный запуск создал дубликаты!"
    print(f"6. Повторный запуск #2 (имитация сбоя до обновления watermark): total_views={after_run2['total_views']} (идемпотентно, 0 дубликатов)")

    db.articles.update_one(
        {"source.source_id": target_source_id, "legacy_id": target_article["legacy_id"]},
        {"$inc": {"metrics.views_count": -delta_views}, "$set": {"updated_at": datetime.now(timezone.utc) + timedelta(seconds=2)}},
    )
    run_incremental_merge(db, dirty_keys)
    new_wm = db.articles.find_one({}, sort=[("updated_at", -1)], projection={"updated_at": 1})["updated_at"]
    db.report_sync_metadata.update_one(
        {"report_name": "report_source_category"},
        {"$set": {"last_aggregated_at": new_wm, "last_incremental_run_at": datetime.now(timezone.utc)}},
    )
    restored = db.report_source_category.find_one({"_id": target_key})
    assert restored["total_views"] == before_views
    print(f"7. Сверка и сдвиг watermark до {new_wm}: total_views восстановлен до {restored['total_views']}")

    client.close()
    print("==================================================================")
    print(" ИНКРЕМЕНТАЛЬНОЕ ОБНОВЛЕНИЕ ПОЛНОСТЬЮ УСТОЙЧИВО К ПОВТОРНОМУ ЗАПУСКУ!")
    print("==================================================================")


if __name__ == "__main__":
    main()
