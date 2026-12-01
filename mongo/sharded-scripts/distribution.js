function requireEnvironmentVariable(name) {
  const value = process.env[name];

  if (!value) {
    throw new Error(`${name} is required`);
  }

  return value;
}

const databaseName = requireEnvironmentVariable("MONGO_APP_DATABASE");
const collectionName = requireEnvironmentVariable("MONGO_DEMO_COLLECTION");
const collection = db.getSiblingDB(databaseName)[collectionName];
const distribution = collection.aggregate([
  { $collStats: { storageStats: {} } },
  {
    $project: {
      _id: 0,
      shard: 1,
      documentCount: "$storageStats.count",
      storageBytes: "$storageStats.storageSize",
      totalIndexBytes: "$storageStats.totalIndexSize"
    }
  },
  { $sort: { shard: 1 } }
]).toArray();

printjson({
  namespace: `${databaseName}.${collectionName}`,
  totalDocuments: collection.countDocuments({}),
  distribution
});
