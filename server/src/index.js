import dotenv from "dotenv";
dotenv.config({ path: new URL("../.env", import.meta.url) });
import cors from "cors";
import express from "express";
import { connectDB, isDBConnected } from "./config/db.js";
import conversationsRouter from "./routes/conversations.js";
import metricsRouter from "./routes/metrics.js";
import opsRouter from "./routes/ops.js";

const app = express();
const PORT = process.env.PORT || 5000;
const CORS_ORIGIN = process.env.CORS_ORIGIN || "http://localhost:5173";

app.use(
  cors({
    origin: CORS_ORIGIN.split(",").map((origin) => origin.trim()),
    credentials: true,
  })
);
app.use(express.json({ limit: "1mb" }));

app.get("/health", (_req, res) => {
  res.json({
    status: "ok",
    service: "express-server",
    db_connected: isDBConnected(),
  });
});

app.use("/api/conversations", conversationsRouter);
app.use("/api/metrics", metricsRouter);
app.use("/api/ops", opsRouter);

async function startServer() {
  try {
    await connectDB();
  } catch (err) {
    console.error("[server] Starting without active DB connection:", err.message);
  }

  app.listen(PORT, () => {
    console.log(`[server] Express listening on http://localhost:${PORT}`);
  });
}

startServer();
