import mongoose from "mongoose";

const eventSchema = new mongoose.Schema(
  {
    awb: { type: String, required: true, index: true },
    conversation_id: { type: String, required: true, index: true },
    event_type: { type: String, required: true, index: true },
    details: { type: mongoose.Schema.Types.Mixed, default: {} },
    created_at: { type: Date, default: Date.now, index: true },
  },
  {
    collection: "events",
    versionKey: false,
  }
);

export const Event = mongoose.model("Event", eventSchema);
