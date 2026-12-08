import json
import random
import threading
import time
import psycopg2
from psycopg2.extras import RealDictCursor
from pymongo import MongoClient
import redis
from redis.exceptions import RedisError
from redis.sentinel import Sentinel
from app.config import Settings

LUA_REGISTER_UNIQUE_VIEW = """
local dedup_key = KEYS[1]
local views_key = KEYS[2]
local trending_key = KEYS[3]
local user_id = ARGV[1]
local article_id = ARGV[2]
local dedup_ttl = tonumber(ARGV[3])
local trending_ttl = tonumber(ARGV[4])

local added = redis.call('SADD', dedup_key, user_id)
redis.call('EXPIRE', dedup_key, dedup_ttl)

local views = tonumber(redis.call('GET', views_key) or '0')
local score = tonumber(redis.call('ZSCORE', trending_key, article_id) or '0')

if added == 1 then
    views = redis.call('INCR', views_key)
    score = tonumber(redis.call('ZINCRBY', trending_key, 1, article_id))
    redis.call('EXPIRE', trending_key, trending_ttl)
end

return {added, views, tostring(score)}
"""

LUA_RATE_LIMIT = """
local key = KEYS[1]
local window_sec = tonumber(ARGV[1])
local limit = tonumber(ARGV[2])

local current = redis.call('INCR', key)
if current == 1 then
    redis.call('EXPIRE', key, window_sec)
end

local allowed = 0
if current <= limit then
    allowed = 1
end

return {allowed, current, limit - current}
"""


class CacheMetrics:
    def __init__(self):
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0
        self.fallbacks = 0
        self.stampede_waits = 0
        self.hit_times = []
        self.miss_times = []

    def record_hit(self, ms: float):
        with self._lock:
            self.hits += 1
            self.hit_times.append(ms)
            if len(self.hit_times) > 1000:
                self.hit_times.pop(0)

    def record_miss(self, ms: float):
        with self._lock:
            self.misses += 1
            self.miss_times.append(ms)
            if len(self.miss_times) > 1000:
                self.miss_times.pop(0)

    def record_fallback(self):
        with self._lock:
            self.fallbacks += 1

    def record_stampede_wait(self):
        with self._lock:
            self.stampede_waits += 1

    def snapshot(self):
        with self._lock:
            total = self.hits + self.misses
            hit_rate = round((self.hits / total) * 100.0, 2) if total > 0 else 0.0
            miss_rate = round((self.misses / total) * 100.0, 2) if total > 0 else 0.0
            avg_hit = round(sum(self.hit_times) / len(self.hit_times), 3) if self.hit_times else 0.0
            avg_miss = round(sum(self.miss_times) / len(self.miss_times), 3) if self.miss_times else 0.0
            return {
                "cache_hits": self.hits,
                "cache_misses": self.misses,
                "cache_fallbacks": self.fallbacks,
                "stampede_waits": self.stampede_waits,
                "hit_rate_percent": hit_rate,
                "miss_rate_percent": miss_rate,
                "avg_hit_ms": avg_hit,
                "avg_miss_ms": avg_miss,
            }


metrics = CacheMetrics()
_mongo_client = None
_sentinel_client = None


def get_pg_conn():
    return psycopg2.connect(
        host=Settings.PG_HOST,
        port=Settings.PG_PORT,
        dbname=Settings.PG_DB,
        user=Settings.PG_USER,
        password=Settings.PG_PASS,
        connect_timeout=3,
        cursor_factory=RealDictCursor,
    )


def get_mongo_db():
    global _mongo_client
    if _mongo_client is None:
        _mongo_client = MongoClient(Settings.mongo_uri(), serverSelectionTimeoutMS=2500)
    return _mongo_client[Settings.MONGO_DB]


def _parse_sentinels():
    pairs = []
    for item in Settings.REDIS_SENTINEL_HOSTS.split(","):
        item = item.strip()
        if ":" in item:
            h, p = item.split(":", 1)
            pairs.append((h.strip(), int(p.strip())))
    return pairs


def get_redis_master():
    global _sentinel_client
    if Settings.REDIS_MODE == "sentinel":
        if _sentinel_client is None:
            _sentinel_client = Sentinel(
                _parse_sentinels(),
                socket_timeout=0.5,
                sentinel_kwargs={"socket_timeout": 0.5},
            )
        return _sentinel_client.master_for(
            Settings.REDIS_SENTINEL_MASTER,
            username=Settings.REDIS_USER,
            password=Settings.REDIS_PASSWORD,
            decode_responses=True,
            socket_timeout=0.8,
        )
    return redis.Redis(
        host=Settings.REDIS_HOST,
        port=Settings.REDIS_PORT,
        username=Settings.REDIS_USER,
        password=Settings.REDIS_PASSWORD,
        decode_responses=True,
        socket_timeout=0.8,
    )


def get_redis_slave():
    global _sentinel_client
    if Settings.REDIS_MODE == "sentinel":
        if _sentinel_client is None:
            _sentinel_client = Sentinel(
                _parse_sentinels(),
                socket_timeout=0.5,
                sentinel_kwargs={"socket_timeout": 0.5},
            )
        return _sentinel_client.slave_for(
            Settings.REDIS_SENTINEL_MASTER,
            username=Settings.REDIS_USER,
            password=Settings.REDIS_PASSWORD,
            decode_responses=True,
            socket_timeout=0.8,
        )
    return get_redis_master()


def cache_get_or_load(cache_key: str, loader_fn, ttl_sec: int = None):
    if ttl_sec is None:
        ttl_sec = Settings.CACHE_TTL_SEC
    t0 = time.perf_counter()
    lock_key = f"lock:{cache_key}"

    try:
        r = get_redis_master()
        cached_raw = r.get(cache_key)
        if cached_raw is not None:
            ms = round((time.perf_counter() - t0) * 1000.0, 3)
            metrics.record_hit(ms)
            return json.loads(cached_raw), "HIT", ms

        acquired = r.set(lock_key, "1", nx=True, ex=5)
        if not acquired:
            metrics.record_stampede_wait()
            for _ in range(8):
                time.sleep(0.05)
                waited_raw = r.get(cache_key)
                if waited_raw is not None:
                    ms = round((time.perf_counter() - t0) * 1000.0, 3)
                    metrics.record_hit(ms)
                    return json.loads(waited_raw), "HIT-AFTER-WAIT", ms

        data = loader_fn()
        jitter = random.randint(0, 30)
        payload = json.dumps(data, ensure_ascii=False, default=str)
        r.set(cache_key, payload, ex=ttl_sec + jitter)
        if acquired:
            r.delete(lock_key)

        ms = round((time.perf_counter() - t0) * 1000.0, 3)
        metrics.record_miss(ms)
        return data, "MISS", ms

    except RedisError:
        metrics.record_fallback()
        data = loader_fn()
        ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return data, "BYPASS-FALLBACK", ms
