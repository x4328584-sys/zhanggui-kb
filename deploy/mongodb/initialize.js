// Runs only for a new data volume. Existing accounts and records are preserved.
const appDatabase = db.getSiblingDB(process.env.MONGO_APP_DATABASE);
appDatabase.createUser({
  user: process.env.MONGO_APP_USERNAME,
  pwd: process.env.MONGO_APP_PASSWORD,
  roles: [{ role: "readWrite", db: process.env.MONGO_APP_DATABASE }]
});
print("[INFO] Application database account initialized.");
