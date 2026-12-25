import dns from "node:dns";
import mongoose from "mongoose";

// Use Cloudflare DNS to avoid local ISP SRV lookup failures for mongodb+srv://
dns.setServers(["1.1.1.1", "1.0.0.1"]);

export async function connectDB() {
  const uri = process.env.MONGODB_URI;
  if (!uri || uri.includes("PASTE_YOUR_MONGODB_ATLAS_URI_HERE")) {
    console.error("[server:db] MONGODB_URI is missing or still a placeholder in server/.env");
    throw new Error("MONGODB_URI is not configured");
  }

  try {
    await mongoose.connect(uri, {
      serverSelectionTimeoutMS: 10000,
    });
    console.log(`[server:db] Connected to MongoDB Atlas (${mongoose.connection.name})`);
  } catch (err) {
    console.error("[server:db] Failed to connect to MongoDB Atlas:", err.message);
    throw err;
  }
}

export function isDBConnected() {
  return mongoose.connection.readyState === 1;
}
