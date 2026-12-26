import axios from "axios";
import express from "express";
import { Conversation } from "../models/Conversation.js";
import { Event } from "../models/Event.js";

const router = express.Router();
const E164_REGEX = /^\+[1-9]\d{6,14}$/;

/**
 * Trigger an outbound Twilio voice call for an Ops case.
 * POST /api/ops/cases/:awb/call { phone: "+91..." }
 */
router.post("/cases/:awb/call", async (req, res) => {
  try {
    const awb = String(req.params.awb || "").trim();
    const phone = String(req.body?.phone || "").trim();

    if (!awb) {
      return res.status(400).json({ error: "AWB is required" });
    }
    if (!E164_REGEX.test(phone)) {
      return res.status(400).json({
        error: "Invalid phone number. Please use E.164 format like +919876543210.",
      });
    }

    const accountSid = (process.env.TWILIO_ACCOUNT_SID || "").trim();
    const authToken = (process.env.TWILIO_AUTH_TOKEN || "").trim();
    const fromNumber = (process.env.TWILIO_FROM_NUMBER || "").trim();
    const publicBaseUrl = (process.env.PUBLIC_BASE_URL || "").trim().replace(/\/$/, "");

    if (!accountSid || !authToken || !fromNumber || !publicBaseUrl) {
      return res.status(503).json({ error: "Voice calling is not configured" });
    }

    const conv = await Conversation.findOne({ awb }).sort({ created_at: -1 });
    if (!conv) {
      return res.status(404).json({ error: "Case not found for this AWB" });
    }

    const voiceUrl = `${publicBaseUrl}/twilio/voice?awb=${encodeURIComponent(awb)}`;
    const statusUrl = `${publicBaseUrl}/twilio/voice/status`;

    const params = new URLSearchParams();
    params.append("To", phone);
    params.append("From", fromNumber);
    params.append("Url", voiceUrl);
    params.append("Method", "POST");
    params.append("StatusCallback", statusUrl);
    params.append("StatusCallbackMethod", "POST");
    params.append("StatusCallbackEvent", "initiated");
    params.append("StatusCallbackEvent", "ringing");
    params.append("StatusCallbackEvent", "answered");
    params.append("StatusCallbackEvent", "completed");

    const twilioEndpoint = `https://api.twilio.com/2010-04-01/Accounts/${encodeURIComponent(accountSid)}/Calls.json`;
    const twilioRes = await axios.post(twilioEndpoint, params.toString(), {
      auth: { username: accountSid, password: authToken },
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      timeout: 15000,
    });

    const callSid = String(twilioRes.data?.sid || "");
    const now = new Date();
    const phoneLast4 = phone.slice(-4);

    await Conversation.updateOne(
      { _id: conv._id },
      {
        $set: {
          call_sid: callSid,
          call_status: "initiated",
          voice_status: "calling",
          voice_call_claimed: true,
          call_started_at: now,
          call_phone_last4: phoneLast4,
          voice_empty_count: 0,
          updated_at: now,
        },
      }
    );

    await Event.create({
      awb,
      conversation_id: String(conv._id),
      event_type: "voice_call_initiated",
      details: {
        call_sid: callSid,
        phone_last4: phoneLast4,
      },
      created_at: now,
    });

    return res.json({
      status: "initiated",
      awb,
      call_sid: callSid,
      call_status: "initiated",
      call_phone_last4: phoneLast4,
    });
  } catch (err) {
    const status = err?.response?.status;
    const twilioMsg = err?.response?.data?.message;
    console.error("Failed to initiate outbound voice call:", status || err?.message);
    if (status && status >= 400 && status < 500) {
      return res.status(400).json({ error: twilioMsg || "Twilio rejected the call request" });
    }
    return res.status(502).json({ error: twilioMsg || "Failed to start voice call" });
  }
});

export default router;
