import axios from "axios";
import express from "express";
import mongoose from "mongoose";
import { AiCall } from "../models/AiCall.js";
import { Conversation } from "../models/Conversation.js";
import { Event } from "../models/Event.js";
import { calculateCallSetUsage } from "../utils/metricsCalculator.js";
import { getGroqPricingFromEnv } from "./metrics.js";

async function buildConversationAiUsage(conversationId) {
  const calls = await AiCall.find({ conversation_id: String(conversationId) }).lean();
  const usage = calculateCallSetUsage(calls, getGroqPricingFromEnv());
  return {
    ...usage,
    cost_inr: usage.cost_inr,
  };
}

const router = express.Router();
const AGENT_SERVICE_URL = (process.env.AGENT_SERVICE_URL || "http://localhost:8000").replace(/\/$/, "");
const AGENT_TIMEOUT_MS = 60000;

function sanitizeConversation(doc) {
  if (!doc) return null;
  const obj = typeof doc.toObject === "function" ? doc.toObject() : { ...doc };
  delete obj.tms_api_key;
  delete obj.voice_call_phone;
  return obj;
}

// POST /api/conversations/demo (creates a brand-new unique sandbox NDR for each visitor)
router.post("/demo", async (_req, res) => {
  try {
    const resp = await axios.post(
      `${AGENT_SERVICE_URL}/internal/sandbox/ndr`,
      {},
      { timeout: AGENT_TIMEOUT_MS }
    );
    res.status(201).json(resp.data);
  } catch (err) {
    console.error("[server:conversations] Demo NDR error:", err.message);
    res.status(502).json({ error: "Could not start a fresh demo chat. Please retry." });
  }
});

// POST /api/conversations/sync (sync newly created sandbox NDRs from TMS via FastAPI)
router.post("/sync", async (_req, res) => {
  try {
    const resp = await axios.post(`${AGENT_SERVICE_URL}/internal/ndr/sync`, {}, { timeout: AGENT_TIMEOUT_MS });
    res.json(resp.data || { synced: 0 });
  } catch (err) {
    console.error("[server:conversations] Sync error:", err.message);
    res.status(502).json({ error: "Failed to sync new NDRs from TMS" });
  }
});

// GET /api/conversations?status=&failure_reason=&language=&awb=
router.get("/", async (req, res) => {
  try {
    const { status, failure_reason, language, awb } = req.query;
    const filter = {};
    if (status) filter.status = status;
    if (failure_reason) filter.failure_reason = failure_reason;
    if (language) filter.language = language;
    if (awb && String(awb).trim()) {
      filter.awb = { $regex: String(awb).trim(), $options: "i" };
    }

    const conversations = await Conversation.find(filter)
      .select("-tms_api_key -voice_call_phone")
      .sort({ updated_at: -1 })
      .limit(200)
      .lean();

    res.json({ conversations });
  } catch (err) {
    console.error("[server:conversations] List error:", err.message);
    res.status(500).json({ error: "Failed to fetch conversations" });
  }
});

// GET /api/conversations/by-awb/:awb (loads or starts conversation via FastAPI)
router.get("/by-awb/:awb", async (req, res) => {
  try {
    const awb = String(req.params.awb || "").trim();
    if (!awb) {
      return res.status(400).json({ error: "AWB is required" });
    }

    let conv = await Conversation.findOne({ awb }).sort({ created_at: -1 }).lean();
    if (!conv) {
      try {
        await axios.post(
          `${AGENT_SERVICE_URL}/internal/conversations/start`,
          { awb },
          { timeout: AGENT_TIMEOUT_MS }
        );
        conv = await Conversation.findOne({ awb }).sort({ created_at: -1 }).lean();
      } catch (agentErr) {
        const status = agentErr.response?.status || 502;
        const detail = agentErr.response?.data?.detail || agentErr.message;
        return res.status(status).json({ error: `Could not initialize conversation: ${detail}` });
      }
    }

    if (!conv || conv.awb !== awb) {
      return res.status(404).json({ error: `Conversation for AWB ${awb} not found` });
    }

    const [timeline, ai_usage] = await Promise.all([
      Event.find({ conversation_id: String(conv._id) }).sort({ created_at: 1 }).lean(),
      buildConversationAiUsage(conv._id),
    ]);

    res.json({
      conversation: sanitizeConversation(conv),
      timeline,
      ai_usage,
    });
  } catch (err) {
    console.error("[server:conversations] Get by AWB error:", err.message);
    res.status(500).json({ error: "Failed to load conversation" });
  }
});

// GET /api/conversations/:id
router.get("/:id", async (req, res) => {
  try {
    const { id } = req.params;
    if (!mongoose.Types.ObjectId.isValid(id)) {
      return res.status(400).json({ error: "Invalid conversation ID" });
    }

    const conv = await Conversation.findById(id).lean();
    if (!conv) {
      return res.status(404).json({ error: "Conversation not found" });
    }

    const [timeline, ai_usage] = await Promise.all([
      Event.find({ conversation_id: String(conv._id) }).sort({ created_at: 1 }).lean(),
      buildConversationAiUsage(conv._id),
    ]);

    res.json({
      conversation: sanitizeConversation(conv),
      timeline,
      ai_usage,
    });
  } catch (err) {
    console.error("[server:conversations] Get one error:", err.message);
    res.status(500).json({ error: "Failed to fetch conversation" });
  }
});

// POST /api/conversations/:id/messages (customer message -> FastAPI agent)
router.post("/:id/messages", async (req, res) => {
  try {
    const { id } = req.params;
    const text = String(req.body?.text || "").trim();
    const via_voice = Boolean(req.body?.via_voice);
    if (!mongoose.Types.ObjectId.isValid(id)) {
      return res.status(400).json({ error: "Invalid conversation ID" });
    }
    if (!text) {
      return res.status(400).json({ error: "Message text is required" });
    }

    const agentResp = await axios.post(
      `${AGENT_SERVICE_URL}/internal/conversations/${id}/messages`,
      { text, via_voice },
      { timeout: AGENT_TIMEOUT_MS }
    );

    const updated = await Conversation.findById(id).lean();
    res.json({
      messages: agentResp.data?.messages || [],
      conversation: sanitizeConversation(updated),
    });
  } catch (err) {
    console.error("[server:conversations] Customer message forward error:", err.message);
    const status = err.response?.status || 502;
    const detail = err.response?.data?.detail || "Agent service error";
    res.status(status).json({ error: detail });
  }
});

// POST /api/conversations/:id/takeover
router.post("/:id/takeover", async (req, res) => {
  try {
    const { id } = req.params;
    if (!mongoose.Types.ObjectId.isValid(id)) {
      return res.status(400).json({ error: "Invalid conversation ID" });
    }

    const conv = await Conversation.findByIdAndUpdate(
      id,
      {
        $set: {
          human_takeover: true,
          status: "human_takeover",
          voice_status: "cancelled",
          voice_cancelled_reason: "human_takeover",
          voice_scheduled_at: null,
          updated_at: new Date(),
        },
      },
      { new: true }
    ).lean();

    if (!conv) {
      return res.status(404).json({ error: "Conversation not found" });
    }

    await Event.create({
      awb: conv.awb,
      conversation_id: String(conv._id),
      event_type: "human_takeover",
      details: { triggered_by: "ops_console" },
      created_at: new Date(),
    });

    res.json({ conversation: sanitizeConversation(conv) });
  } catch (err) {
    console.error("[server:conversations] Human takeover error:", err.message);
    res.status(500).json({ error: "Failed to activate human takeover" });
  }
});

// POST /api/conversations/:id/release (hand chat back to AI agent)
router.post("/:id/release", async (req, res) => {
  try {
    const { id } = req.params;
    if (!mongoose.Types.ObjectId.isValid(id)) {
      return res.status(400).json({ error: "Invalid conversation ID" });
    }

    const existing = await Conversation.findById(id);
    if (!existing) {
      return res.status(404).json({ error: "Conversation not found" });
    }

    const now = new Date();
    existing.human_takeover = false;
    if (existing.status === "human_takeover") {
      existing.status = "in_progress";
    }
    if (existing.state === "closed") {
      existing.state = "awaiting_customer";
    }
    existing.updated_at = now;
    await existing.save();

    await Event.create({
      awb: existing.awb,
      conversation_id: String(existing._id),
      event_type: "ai_resumed",
      details: { triggered_by: "ops_console" },
      created_at: now,
    });

    res.json({ conversation: sanitizeConversation(existing) });
  } catch (err) {
    console.error("[server:conversations] Release to AI error:", err.message);
    res.status(500).json({ error: "Failed to hand conversation back to AI" });
  }
});

// POST /api/conversations/:id/ops-message
router.post("/:id/ops-message", async (req, res) => {
  try {
    const { id } = req.params;
    const text = String(req.body?.text || "").trim();
    if (!mongoose.Types.ObjectId.isValid(id)) {
      return res.status(400).json({ error: "Invalid conversation ID" });
    }
    if (!text) {
      return res.status(400).json({ error: "Ops message text is required" });
    }

    const existing = await Conversation.findById(id);
    if (!existing) {
      return res.status(404).json({ error: "Conversation not found" });
    }

    const now = new Date();
    existing.messages.push({ sender: "ops", text, time: now });
    existing.human_takeover = true;
    if (existing.status === "in_progress") {
      existing.status = "human_takeover";
    }
    existing.updated_at = now;
    await existing.save();

    await Event.create({
      awb: existing.awb,
      conversation_id: String(existing._id),
      event_type: "message_sent",
      details: { sender: "ops" },
      created_at: now,
    });

    res.json({ conversation: sanitizeConversation(existing) });
  } catch (err) {
    console.error("[server:conversations] Ops message error:", err.message);
    res.status(500).json({ error: "Failed to send ops message" });
  }
});

export default router;
