#!/usr/bin/env python3
import sys
import urllib.parse
from datetime import datetime, timezone
import psycopg2
from psycopg2.extras import RealDictCursor
from pymongo import MongoClient, UpdateOne

PG_HOST = "127.0.0.1"
PG_PORT = 5432
PG_DB = "mydb"
PG_USER = "flyway_user"
PG_PASS = "flyway_password"

MONGO_USER = "news_app_user"
MONGO_PASS = urllib.parse.quote_plus("AppSuperPass2026!")
MONGO_URI = f"mongodb://{MONGO_USER}:{MONGO_PASS}@127.0.0.1:27020/news_aggregator?authSource=news_aggregator"

CATEGORY_HIERARCHY = [
    {"category_id": 0, "name": "Все новости", "parent_category_id": None, "level": 0},
    {"category_id": 1, "name": "Политика и общество", "parent_category_id": 0, "level": 1},
    {"category_id": 2, "name": "Экономика и бизнес", "parent_category_id": 0, "level": 1},
    {"category_id": 3, "name": "Технологии и IT", "parent_category_id": 0, "level": 1},
    {"category_id": 4, "name": "Наука и космос", "parent_category_id": 0, "level": 1},
    {"category_id": 5, "name": "Базы данных", "parent_category_id": 3, "level": 2},
    {"category_id": 6, "name": "ИИ и машинное обучение", "parent_category_id": 3, "level": 2},
    {"category_id": 7, "name": "Кибербезопасность", "parent_category_id": 3, "level": 2},
    {"category_id": 8, "name": "Макроэкономика", "parent_category_id": 2, "level": 2},
    {"category_id": 9, "name": "Рынки и биржи", "parent_category_id": 2, "level": 2},
    {"category_id": 10, "name": "Астрофизика", "parent_category_id": 4, "level": 2},
    {"category_id": 11, "name": "Медицина", "parent_category_id": 4, "level": 2},
    {"category_id": 12, "name": "Урбанистика", "parent_category_id": 1, "level": 2},
    {"category_id": 13, "name": "Облачные СУБД", "parent_category_id": 5, "level": 3},
    {"category_id": 14, "name": "NoSQL и Redis", "parent_category_id": 5, "level": 3},
    {"category_id": 15, "name": "LLM и нейросети", "parent_category_id": 6, "level": 3},
    {"category_id": 16, "name": "DevSecOps", "parent_category_id": 7, "level": 3},
    {"category_id": 17, "name": "Финтех", "parent_category_id": 9, "level": 3},
    {"category_id": 18, "name": "Венчурные инвестиции", "parent_category_id": 9, "level": 3},
    {"category_id": 19, "name": "Экзопланеты", "parent_category_id": 10, "level": 3},
    {"category_id": 20, "name": "Биотехнологии", "parent_category_id": 11, "level": 3},
]

FALLBACK_TAGS = [
    "postgresql", "mongodb", "redis", "sharding", "analytics",
    "cloud", "ai", "security", "fintech", "highload"
]


def main():
    print("==================================================================")
    print(" СПРИНТ 7: НАПОЛНЕНИЕ ШАРДИРОВАННОГО КЛАСТЕРА (news_aggregator)")
    print("==================================================================")

    pg_conn = psycopg2.connect(
        host=PG_HOST, port=PG_PORT, dbname=PG_DB, user=PG_USER, password=PG_PASS
    )
    mongo_client = MongoClient(MONGO_URI)
    db = mongo_client["news_aggregator"]

    cat_map = {c["category_id"]: c["name"] for c in CATEGORY_HIERARCHY if c["category_id"] > 0}
    cat_ops = [
        UpdateOne({"category_id": c["category_id"]}, {"$set": c}, upsert=True)
        for c in CATEGORY_HIERARCHY
    ]
    db.categories_tree.bulk_write(cat_ops, ordered=False)
    print(f"[1/4] Иерархия категорий (categories_tree): {db.categories_tree.count_documents({})} узлов")

    pg_cur = pg_conn.cursor(name="sprint7_sharded_seeder", cursor_factory=RealDictCursor)
    pg_cur.itersize = 2500
    query = """
    SELECT
        n.news_id AS legacy_id,
        n.title,
        n.summary,
        n.content,
        n.external_url,
        n.status,
        n.published_at,
        n.created_at,
        json_build_object(
            'source_id', s.source_id,
            'name', s.name,
            'url', s.url,
            'type', s.type
        ) AS source,
        COALESCE(
            json_agg(
                DISTINCT jsonb_build_object(
                    'category_id', c.category_id,
                    'name', c.name
                )
            ) FILTER (WHERE c.category_id IS NOT NULL), '[]'
        ) AS categories,
        COALESCE(
            array_agg(DISTINCT t.name) FILTER (WHERE t.name IS NOT NULL), '{}'
        ) AS tags
    FROM news n
    JOIN sources s ON n.source_id = s.source_id
    LEFT JOIN news_categories nc ON n.news_id = nc.news_id
    LEFT JOIN categories c ON nc.category_id = c.category_id
    LEFT JOIN news_tags nt ON n.news_id = nt.news_id
    LEFT JOIN tags t ON nt.tag_id = t.tag_id
    WHERE n.news_id <= 50000
    GROUP BY n.news_id, s.source_id, s.name, s.url, s.type
    ORDER BY n.news_id;
    """
    pg_cur.execute(query)

    batch = []
    total = 0
    now_utc = datetime.now(timezone.utc)
    for row in pg_cur:
        legacy_id = int(row["legacy_id"])
        source_obj = row["source"]
        source_id = int(source_obj["source_id"])
        source_obj["source_id"] = source_id

        categories = row["categories"] or []
        if not categories:
            cid = ((legacy_id - 1) % 20) + 1
            categories = [{"category_id": cid, "name": cat_map[cid]}]

        tags = list(row["tags"]) if row["tags"] else []
        if not tags:
            tags = [
                FALLBACK_TAGS[legacy_id % len(FALLBACK_TAGS)],
                FALLBACK_TAGS[(legacy_id * 3 + 1) % len(FALLBACK_TAGS)],
            ]

        title = row["title"] if row["title"] and len(row["title"]) >= 3 else f"Новость #{legacy_id}"
        ext_url = row["external_url"] if row["external_url"] and row["external_url"].startswith("http") else f"https://news.example.com/{legacy_id}"
        status = row["status"] if row["status"] in ("active", "hidden", "duplicate", "archived") else "active"

        doc = {
            "legacy_id": legacy_id,
            "title": title[:300],
            "summary": row["summary"],
            "content": row["content"],
            "external_url": ext_url,
            "status": status,
            "published_at": row["published_at"],
            "created_at": row["created_at"],
            "updated_at": now_utc,
            "source": source_obj,
            "categories": categories,
            "tags": tags,
            "metrics": {
                "views_count": int((legacy_id * 37) % 5000),
                "favorites_count": int((legacy_id * 11) % 300),
                "comments_count": int(legacy_id % 15),
            },
            "schema_version": 1,
        }
        batch.append(
            UpdateOne(
                {"source.source_id": source_id, "legacy_id": legacy_id},
                {"$setOnInsert": doc},
                upsert=True,
            )
        )
        if len(batch) >= 2500:
            db.articles.bulk_write(batch, ordered=False)
            total += len(batch)
            print(f"  Загружено статей в шард-кластер: {total}...")
            batch = []

    if batch:
        db.articles.bulk_write(batch, ordered=False)
        total += len(batch)

    pg_cur.close()
    pg_conn.close()
    actual_articles = db.articles.count_documents({})
    print(f"[2/4] Коллекция articles в шард-кластере: {actual_articles} документов")

    sample_articles = list(
        db.articles.find({"status": "active"}, {"_id": 1, "legacy_id": 1}).sort("legacy_id", 1).limit(300)
    )

    if db.comments.count_documents({}) < 500 and sample_articles:
        db.comments.delete_many({})
        root_comments = []
        for idx, art in enumerate(sample_articles):
            root_comments.append({
                "article_id": art["_id"],
                "parent_comment_id": None,
                "author": {"user_id": (idx % 50) + 1, "name": f"Читатель #{(idx % 50) + 1}"},
                "content": f"Аналитический комментарий уровня 1 к статье {art['legacy_id']}",
                "status": "published",
                "likes_count": int((idx * 5) % 120),
                "created_at": now_utc,
                "schema_version": 1,
            })
        root_res = db.comments.insert_many(root_comments)
        reply_comments = []
        for idx, parent_id in enumerate(root_res.inserted_ids[:200]):
            reply_comments.append({
                "article_id": sample_articles[idx]["_id"],
                "parent_comment_id": parent_id,
                "author": {"user_id": ((idx + 7) % 50) + 1, "name": f"Эксперт #{((idx + 7) % 50) + 1}"},
                "content": f"Ответ уровня 2 на комментарий #{idx}",
                "status": "published",
                "likes_count": int((idx * 3) % 60),
                "created_at": now_utc,
                "schema_version": 1,
            })
        reply_res = db.comments.insert_many(reply_comments)
        nested_comments = []
        for idx, parent_id in enumerate(reply_res.inserted_ids[:100]):
            nested_comments.append({
                "article_id": sample_articles[idx]["_id"],
                "parent_comment_id": parent_id,
                "author": {"user_id": ((idx + 13) % 50) + 1, "name": f"Модератор #{((idx + 13) % 50) + 1}"},
                "content": f"Уточнение уровня 3 в дискуссии #{idx}",
                "status": "published",
                "likes_count": int(idx % 25),
                "created_at": now_utc,
                "schema_version": 1,
            })
        db.comments.insert_many(nested_comments)
    print(f"[3/4] Коллекция comments (с ветками parent_comment_id): {db.comments.count_documents({})} документов")

    user_ops = []
    for uid in range(1, 101):
        bookmarks = [
            sample_articles[(uid * k) % len(sample_articles)]["_id"]
            for k in range(1, 6)
        ] if sample_articles else []
        user_ops.append(
            UpdateOne(
                {"legacy_user_id": uid},
                {
                    "$set": {
                        "legacy_user_id": uid,
                        "name": f"Пользователь #{uid}",
                        "email": f"user{uid}@news-aggregator.local",
                        "role": "editor" if uid <= 10 else "user",
                        "preferences": {"ui_theme": "dark" if uid % 2 == 0 else "light", "notifications_enabled": True},
                        "bookmarked_article_ids": bookmarks,
                        "schema_version": 1,
                    }
                },
                upsert=True,
            )
        )
    if user_ops:
        db.user_profiles.bulk_write(user_ops, ordered=False)
    print(f"[4/4] Коллекция user_profiles (с закладками M:N): {db.user_profiles.count_documents({})} документов")

    mongo_client.close()
    print("==================================================================")
    print(" НАПОЛНЕНИЕ ДАННЫМИ УСПЕШНО ЗАВЕРШЕНО!")
    print("==================================================================")


if __name__ == "__main__":
    main()
