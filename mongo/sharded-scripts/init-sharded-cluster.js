function requireEnvironmentVariable(name) {
  const value = process.env[name];

  if (!value) {
    throw new Error(`${name} is required`);
  }

  return value;
}

const shard1ReplicaSet = requireEnvironmentVariable("MONGO_SHARD1_REPLICA_SET");
const shard2ReplicaSet = requireEnvironmentVariable("MONGO_SHARD2_REPLICA_SET");
const applicationDatabaseName = requireEnvironmentVariable("MONGO_APP_DATABASE");
const applicationUsername = requireEnvironmentVariable("MONGO_APP_USERNAME");
const applicationPassword = requireEnvironmentVariable("MONGO_APP_PASSWORD");
const analystUsername = requireEnvironmentVariable("MONGO_ANALYST_USERNAME");
const analystPassword = requireEnvironmentVariable("MONGO_ANALYST_PASSWORD");
const collectionName = requireEnvironmentVariable("MONGO_DEMO_COLLECTION");
const adminDatabase = db.getSiblingDB("admin");

function addShardIfMissing(shardName, connectionString) {
  const shards = adminDatabase.runCommand({ listShards: 1 }).shards;

  if (!shards.some((shard) => shard._id === shardName)) {
    printjson(adminDatabase.runCommand({
      addShard: connectionString,
      name: shardName
    }));
  }
}

addShardIfMissing("shard1", `${shard1ReplicaSet}/shard1:27017`);
addShardIfMissing("shard2", `${shard2ReplicaSet}/shard2:27017`);

const applicationDatabase = db.getSiblingDB(applicationDatabaseName);

if (applicationDatabase.getUser(applicationUsername)) {
  applicationDatabase.updateUser(applicationUsername, {
    pwd: applicationPassword,
    roles: [{ role: "readWrite", db: applicationDatabaseName }]
  });
} else {
  applicationDatabase.createUser({
    user: applicationUsername,
    pwd: applicationPassword,
    roles: [{ role: "readWrite", db: applicationDatabaseName }]
  });
}

if (applicationDatabase.getUser(analystUsername)) {
  applicationDatabase.updateUser(analystUsername, {
    pwd: analystPassword,
    roles: [{ role: "read", db: applicationDatabaseName }]
  });
} else {
  applicationDatabase.createUser({
    user: analystUsername,
    pwd: analystPassword,
    roles: [{ role: "read", db: applicationDatabaseName }]
  });
}

const articlesValidator = {
  $jsonSchema: {
    bsonType: "object",
    required: ["legacy_id", "title", "source", "status", "published_at", "schema_version"],
    properties: {
      legacy_id: { bsonType: ["int", "long"] },
      title: { bsonType: "string", minLength: 3, maxLength: 300 },
      summary: { bsonType: ["string", "null"] },
      content: { bsonType: ["string", "null"] },
      external_url: { bsonType: "string", pattern: "^https?://.+" },
      status: { enum: ["active", "hidden", "duplicate", "archived"] },
      published_at: { bsonType: "date" },
      created_at: { bsonType: "date" },
      updated_at: { bsonType: "date" },
      source: {
        bsonType: "object",
        required: ["source_id", "name"],
        properties: {
          source_id: { bsonType: ["int", "long"] },
          name: { bsonType: "string" },
          url: { bsonType: "string" },
          type: { enum: ["rss", "api", "web_scraping"] }
        }
      },
      categories: {
        bsonType: "array",
        items: {
          bsonType: "object",
          required: ["category_id", "name"],
          properties: {
            category_id: { bsonType: ['int', 'long'] },
            name: { bsonType: 'string' }
          }
        }
      },
      tags: {
        bsonType: "array",
        items: { bsonType: "string" }
      },
      metrics: {
        bsonType: "object",
        properties: {
          views_count: { bsonType: ["int", "long"] },
          favorites_count: { bsonType: ["int", "long"] },
          comments_count: { bsonType: ["int", "long"] }
        }
      },
      schema_version: { bsonType: "int", minimum: 1 }
    }
  }
};

if (applicationDatabase.getCollectionNames().includes(collectionName)) {
  applicationDatabase.runCommand({
    collMod: collectionName,
    validator: articlesValidator,
    validationLevel: "strict",
    validationAction: "error"
  });
} else {
  applicationDatabase.createCollection(collectionName, {
    validator: articlesValidator,
    validationLevel: "strict",
    validationAction: "error"
  });
}

const collection = applicationDatabase[collectionName];
collection.createIndex({ "source.source_id": "hashed" }, { name: "ix_source_id_hashed" });
collection.createIndex({ "source.source_id": 1, legacy_id: 1 }, { unique: true, name: "ix_source_legacy_unique" });
collection.createIndex({ legacy_id: 1 }, { name: "ix_legacy_id" });
collection.createIndex({ "source.source_id": 1, status: 1, published_at: -1 }, { name: "ix_source_status_pubdate" });
collection.createIndex({ status: 1, "categories.category_id": 1, "metrics.views_count": -1 }, { name: "ix_cat_status_views" });
collection.createIndex({ tags: 1 }, { name: "ix_articles_tags" });
collection.createIndex({ updated_at: 1 }, { name: "ix_articles_updated_at" });

const configDb = db.getSiblingDB("config");
const namespace = `${applicationDatabaseName}.${collectionName}`;
const collectionMetadata = configDb.collections.findOne({ _id: namespace });

if (!collectionMetadata || collectionMetadata.dropped) {
  printjson(adminDatabase.runCommand({
    shardCollection: namespace,
    key: { "source.source_id": "hashed" }
  }));
}

for (const helperColl of ["comments", "user_profiles", "categories_tree", "report_source_category", "report_sync_metadata"]) {
  if (!applicationDatabase.getCollectionNames().includes(helperColl)) {
    applicationDatabase.createCollection(helperColl);
  }
}

applicationDatabase.comments.createIndex({ article_id: 1, created_at: -1 }, { name: "ix_comments_article_date" });
applicationDatabase.comments.createIndex({ parent_comment_id: 1 }, { name: "ix_comments_parent" });
applicationDatabase.comments.createIndex({ "author.user_id": 1 }, { name: "ix_comments_author" });
applicationDatabase.user_profiles.createIndex({ legacy_user_id: 1 }, { unique: true, name: "ix_user_profiles_legacy" });
applicationDatabase.categories_tree.createIndex({ category_id: 1 }, { unique: true, name: "ix_cat_tree_id" });
applicationDatabase.categories_tree.createIndex({ parent_category_id: 1 }, { name: "ix_cat_tree_parent" });
applicationDatabase.report_sync_metadata.createIndex({ report_name: 1 }, { unique: true, name: "ix_report_sync_name" });

print(`Initialized sharded cluster collections in: ${applicationDatabaseName} (primary sharded: ${namespace})`);
