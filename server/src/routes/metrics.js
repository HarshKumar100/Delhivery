import express from "express";
import { AiCall } from "../models/AiCall.js";
import { Conversation } from "../models/Conversation.js";
import { computeMetrics } from "../utils/metricsCalculator.js";

const router = express.Router();

export function getGroqPricingFromEnv() {
  const models = {};
  for (const [key, val] of Object.entries(process.env)) {
    if (key.startsWith("GROQ_PRICE_") && key.endsWith("_IN")) {
      const prefix = key.slice(0, -3);
      models[prefix] = models[prefix] || { inUsd: 0, outUsd: 0 };
      models[prefix].inUsd = Number(val || 0);
    } else if (key.startsWith("GROQ_PRICE_") && key.endsWith("_OUT")) {
      const prefix = key.slice(0, -4);
      models[prefix] = models[prefix] || { inUsd: 0, outUsd: 0 };
      models[prefix].outUsd = Number(val || 0);
    }
  }
  return {
    usdToInr: Number(process.env.USD_TO_INR || 0),
    models,
  };
}

// GET /api/metrics - computed live from MongoDB
router.get("/", async (_req, res) => {
  try {
    const [all, aiCalls] = await Promise.all([
      Conversation.find(
        {},
        { status: 1, cost_tracked: 1, created_at: 1, updated_at: 1, messages: { $slice: 1 } }
      ).lean(),
      AiCall.find(
        {},
        { conversation_id: 1, model: 1, input_tokens: 1, output_tokens: 1, tokens_known: 1, success: 1 }
      ).lean(),
    ]);

    res.json(computeMetrics(all, aiCalls, getGroqPricingFromEnv()));
  } catch (err) {
    console.error("[server:metrics] Calculation error:", err.message);
    res.status(500).json({ error: "Failed to calculate metrics" });
  }
});

export default router;
