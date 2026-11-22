import { neon } from "@neondatabase/serverless";

let sqlClient: ReturnType<typeof neon> | undefined;

/** Lazily initialize the required Neon serverless SQL client. */
export function getSql(): ReturnType<typeof neon> {
  if (!sqlClient) {
    const databaseUrl = process.env.DATABASE_URL;
    if (!databaseUrl) throw new Error("DATABASE_URL is not available in this Neon Function");
    sqlClient = neon(databaseUrl);
  }
  return sqlClient;
}
