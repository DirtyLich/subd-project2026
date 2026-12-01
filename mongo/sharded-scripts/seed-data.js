function requireEnvironmentVariable(name) {
  const value = process.env[name];

  if (!value) {
    throw new Error(`${name} is required`);
  }

  return value;
}

const databaseName = requireEnvironmentVariable("MONGO_APP_DATABASE");
const collectionName = requireEnvironmentVariable("MONGO_DEMO_COLLECTION");
const requestedDocumentCount = Number(requireEnvironmentVariable("MONGO_SEED_DOCUMENTS"));

if (!Number.isInteger(requestedDocumentCount) || requestedDocumentCount <= 0) {
  throw new Error("MONGO_SEED_DOCUMENTS must be a positive integer");
}

const collection = db.getSiblingDB(databaseName)[collectionName];
const eventTypes = ["view", "search", "purchase", "refund", "support"];
const baseTimestamp = Date.parse("2026-01-01T00:00:00Z");
const batchSize = 1000;

for (let start = 0; start < requestedDocumentCount; start += batchSize) {
  const end = Math.min(start + batchSize, requestedDocumentCount);
  const operations = [];

  for (let index = start; index < end; index += 1) {
    const tenantId = `tenant-${String(index % 100).padStart(3, "0")}`;
    const seedId = Long.fromNumber(index);
    const document = {
      tenantId,
      seedId,
      eventType: eventTypes[index % eventTypes.length],
      createdAt: new Date(baseTimestamp + index * 1000),
      amount: Number(((index % 10000) / 100).toFixed(2)),
      payload: `seed-payload-${index}-${"x".repeat(64)}`
    };

    operations.push({
      updateOne: {
        filter: { tenantId, seedId },
        update: { $setOnInsert: document },
        upsert: true
      }
    });
  }

  collection.bulkWrite(operations, { ordered: false });
  print(`Processed ${end} of ${requestedDocumentCount} documents.`);
}

printjson({
  requestedDocumentCount,
  actualDocumentCount: collection.countDocuments({})
});
