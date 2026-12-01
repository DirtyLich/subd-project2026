#!/usr/bin/env python3
import json
import sys
import urllib.parse
from datetime import datetime, timezone
from pymongo import MongoClient

MONGO_USER = "news_app_user"
MONGO_PASS = urllib.parse.quote_plus("AppSuperPass2026!")
MONGO_URI = f"mongodb://{MONGO_USER}:{MONGO_PASS}@127.0.0.1:27020/news_aggregator?authSource=news_aggregator"


def print_json_section(title, data):
    print(f"\n--- {title} ---")
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def main():
    client = MongoClient(MONGO_URI)
    db = client["news_aggregator"]

    print("==================================================================")
    print(" СПРИНТ 7: АНАЛИТИЧЕСКИЕ AGGREGATION PIPELINES (MONGODB)")
    print("==================================================================")

    pipeline_lookup_unwind = [
        {"$match": {"status": "active", "legacy_id": {"$lte": 300}}},
        {
            "$lookup": {
                "from": "comments",
                "localField": "_id",
                "foreignField": "article_id",
                "as": "article_comments",
            }
        },
        {"$unwind": "$article_comments"},
        {"$unwind": "$categories"},
        {
            "$group": {
                "_id": {
                    "category_id": "$categories.category_id",
                    "category_name": "$categories.name",
                },
                "articles_with_comments": {"$addToSet": "$_id"},
                "total_joined_comments": {"$sum": 1},
                "total_comment_likes": {"$sum": "$article_comments.likes_count"},
                "avg_article_views": {"$avg": "$metrics.views_count"},
                "sample_comment": {"$first": "$article_comments.content"},
            }
        },
        {
            "$project": {
                "_id": 0,
                "category_id": "$_id.category_id",
                "category_name": "$_id.category_name",
                "commented_articles_count": {"$size": "$articles_with_comments"},
                "total_joined_comments": 1,
                "total_comment_likes": 1,
                "avg_article_views": {"$round": ["$avg_article_views", 1]},
                "sample_comment": 1,
            }
        },
        {"$sort": {"total_joined_comments": -1, "category_id": 1}},
        {"$limit": 5},
    ]
    res_report1 = list(db.articles.aggregate(pipeline_lookup_unwind))
    assert len(res_report1) > 0, "Отчёт 1 ($lookup + $unwind) не вернул строк!"
    print_json_section("1. ОТЧЁТ $lookup + $unwind (Вовлеченность по категориям, топ-5)", res_report1)

    pipeline_facet_bucket = [
        {
            "$facet": {
                "views_buckets": [
                    {
                        "$bucket": {
                            "groupBy": "$metrics.views_count",
                            "boundaries": [0, 500, 1500, 3000, 5001],
                            "default": "5000+",
                            "output": {
                                "articles_count": {"$sum": 1},
                                "avg_favorites": {"$avg": "$metrics.favorites_count"},
                                "total_comments": {"$sum": "$metrics.comments_count"},
                            },
                        }
                    },
                    {
                        "$project": {
                            "range_from": "$_id",
                            "articles_count": 1,
                            "avg_favorites": {"$round": ["$avg_favorites", 2]},
                            "total_comments": 1,
                        }
                    },
                ],
                "top_tags": [
                    {"$unwind": "$tags"},
                    {
                        "$group": {
                            "_id": "$tags",
                            "articles_count": {"$sum": 1},
                            "avg_views": {"$avg": "$metrics.views_count"},
                        }
                    },
                    {"$sort": {"articles_count": -1, "_id": 1}},
                    {"$limit": 5},
                    {
                        "$project": {
                            "_id": 0,
                            "tag": "$_id",
                            "articles_count": 1,
                            "avg_views": {"$round": ["$avg_views", 1]},
                        }
                    },
                ],
                "status_summary": [
                    {
                        "$group": {
                            "_id": "$status",
                            "count": {"$sum": 1},
                            "total_views": {"$sum": "$metrics.views_count"},
                        }
                    },
                    {"$sort": {"count": -1}},
                ],
                "source_types": [
                    {
                        "$group": {
                            "_id": "$source.type",
                            "count": {"$sum": 1},
                            "avg_views": {"$avg": "$metrics.views_count"},
                        }
                    },
                    {
                        "$project": {
                            "source_type": "$_id",
                            "count": 1,
                            "avg_views": {"$round": ["$avg_views", 1]},
                        }
                    },
                    {"$sort": {"count": -1}},
                ],
            }
        }
    ]
    res_report2 = list(db.articles.aggregate(pipeline_facet_bucket))
    assert len(res_report2) == 1 and len(res_report2[0]["views_buckets"]) > 0, "Отчёт 2 ($facet + $bucket) пуст!"
    print_json_section("2. ОТЧЁТ $facet + $bucket (Многомерный дашборд статей)", res_report2[0])

    pipeline_merge_report = [
        {"$match": {"status": {"$in": ["active", "archived"]}}},
        {"$unwind": "$categories"},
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

    db.report_source_category.delete_many({})
    list(db.articles.aggregate(pipeline_merge_report))
    count_first_run = db.report_source_category.count_documents({})
    list(db.articles.aggregate(pipeline_merge_report))
    count_second_run = db.report_source_category.count_documents({})
    assert count_first_run > 0 and count_first_run == count_second_run, "Ошибка идемпотентности $merge!"

    max_updated_doc = db.articles.find_one({}, sort=[("updated_at", -1)], projection={"updated_at": 1})
    watermark_ts = max_updated_doc["updated_at"] if max_updated_doc else datetime.now(timezone.utc)
    db.report_sync_metadata.update_one(
        {"report_name": "report_source_category"},
        {
            "$set": {
                "last_aggregated_at": watermark_ts,
                "last_full_rebuild_at": datetime.now(timezone.utc),
                "total_groups": count_second_run,
            }
        },
        upsert=True,
    )

    sample_merged = list(
        db.report_source_category.find().sort("total_views", -1).limit(3)
    )
    print_json_section(
        f"3. МАТЕРИАЛИЗОВАННЫЙ ОТЧЁТ $merge (report_source_category: {count_first_run} -> повтор: {count_second_run} групп, 0 дубликатов)",
        sample_merged,
    )

    pipeline_graph_categories = [
        {"$match": {"category_id": 3}},
        {
            "$graphLookup": {
                "from": "categories_tree",
                "startWith": "$category_id",
                "connectFromField": "category_id",
                "connectToField": "parent_category_id",
                "as": "descendants",
                "depthField": "hierarchy_depth",
            }
        },
        {"$unwind": "$descendants"},
        {
            "$lookup": {
                "from": "report_source_category",
                "localField": "descendants.category_id",
                "foreignField": "_id.category_id",
                "as": "category_stats",
            }
        },
        {
            "$project": {
                "_id": 0,
                "root_category": "$name",
                "sub_category_id": "$descendants.category_id",
                "sub_category_name": "$descendants.name",
                "depth_from_root": {"$add": ["$descendants.hierarchy_depth", 1]},
                "subtree_articles": {"$sum": "$category_stats.articles_count"},
                "subtree_views": {"$sum": "$category_stats.total_views"},
            }
        },
        {"$sort": {"depth_from_root": 1, "sub_category_id": 1}},
    ]
    res_graph_cat = list(db.categories_tree.aggregate(pipeline_graph_categories))
    assert len(res_graph_cat) > 0, "Отчёт $graphLookup (иерархия категорий) пуст!"
    print_json_section("4А. ДОП. ОТЧЁТ $graphLookup (Иерархия подкатегорий 'Технологии и IT')", res_graph_cat)

    pipeline_graph_comments = [
        {"$match": {"parent_comment_id": None}},
        {
            "$graphLookup": {
                "from": "comments",
                "startWith": "$_id",
                "connectFromField": "_id",
                "connectToField": "parent_comment_id",
                "as": "thread_replies",
                "depthField": "reply_depth",
            }
        },
        {
            "$project": {
                "_id": 0,
                "root_comment_id": "$_id",
                "article_id": 1,
                "root_content": "$content",
                "total_nested_replies": {"$size": "$thread_replies"},
                "max_reply_depth": {"$max": "$thread_replies.reply_depth"},
            }
        },
        {"$sort": {"total_nested_replies": -1}},
        {"$limit": 3},
    ]
    res_graph_comm = list(db.comments.aggregate(pipeline_graph_comments))
    assert len(res_graph_comm) > 0, "Отчёт $graphLookup (дерево комментариев) пуст!"
    print_json_section("4Б. ДОП. ОТЧЁТ $graphLookup (Дерево дискуссий комментариев, топ-3)", res_graph_comm)

    client.close()
    print("\n==================================================================")
    print(" ВСЕ АНАЛИТИЧЕСКИЕ PIPELINES УСПЕШНО ВЫПОЛНЕНЫ И ПРОВЕРЕНЫ!")
    print("==================================================================")


if __name__ == "__main__":
    main()
