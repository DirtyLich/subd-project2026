import os
import urllib.parse


class Settings:
    PG_HOST = os.getenv("PG_HOST", "postgres_db")
    PG_PORT = int(os.getenv("PG_PORT", "5432"))
    PG_DB = os.getenv("PG_DB", "mydb")
    PG_USER = os.getenv("PG_USER", "flyway_user")
    PG_PASS = os.getenv("PG_PASS", "flyway_password")

    MONGO_USER = os.getenv("MONGO_USER", "news_app_user")
    MONGO_PASS = os.getenv("MONGO_PASS", "AppSuperPass2026!")
    MONGO_HOST = os.getenv("MONGO_HOST", "mongos")
    MONGO_PORT = int(os.getenv("MONGO_PORT", "27017"))
    MONGO_DB = os.getenv("MONGO_DB", "news_aggregator")

    @classmethod
    def mongo_uri(cls):
        user = urllib.parse.quote_plus(cls.MONGO_USER)
        pwd = urllib.parse.quote_plus(cls.MONGO_PASS)
        return f"mongodb://{user}:{pwd}@{cls.MONGO_HOST}:{cls.MONGO_PORT}/{cls.MONGO_DB}?authSource={cls.MONGO_DB}"

    REDIS_MODE = os.getenv("REDIS_MODE", "sentinel")
    REDIS_HOST = os.getenv("REDIS_HOST", "redis-master")
    REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))
    REDIS_SENTINEL_HOSTS = os.getenv(
        "REDIS_SENTINEL_HOSTS",
        "redis-sentinel-1:26379,redis-sentinel-2:26379,redis-sentinel-3:26379",
    )
    REDIS_SENTINEL_MASTER = os.getenv("REDIS_SENTINEL_MASTER", "mymaster")
    REDIS_USER = os.getenv("REDIS_USER", "news_app")
    REDIS_PASSWORD = os.getenv("REDIS_PASSWORD", "RedisAppPass2026!")
    CACHE_TTL_SEC = int(os.getenv("CACHE_TTL_SEC", "300"))
