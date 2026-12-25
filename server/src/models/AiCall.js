import mongoose from "mongoose";

const aiCallSchema = new mongoose.Schema(
  {
    conversation_id: { type: String, required: true, index: true },
    awb: { type: String, required: true, index: true },
    model: { type: String, default: "" },
    purpose: { type: String, default: "intent_and_reply" },
    input_tokens: { type: Number, default: null },
    output_tokens: { type: Number, default: null },
    tokens_known: { type: Boolean, default: false },
    success: { type: Boolean, default: true },
    error_type: { type: String, default: "" },
    created_at: { type: Date, default: Date.now, index: true },
  },
  {
    collection: "ai_calls",
    versionKey: false,
  }
);

export const AiCall = mongoose.model("AiCall", aiCallSchema);
