import mongoose from "mongoose";

export const CONVERSATION_STATUSES = [
  "in_progress",
  "rescheduled",
  "address_updated",
  "prepaid_switch",
  "rto_confirmed",
  "opted_out",
  "human_takeover",
];

const messageSchema = new mongoose.Schema(
  {
    sender: {
      type: String,
      enum: ["agent", "customer", "ops"],
      required: true,
    },
    text: {
      type: String,
      required: true,
    },
    via_voice: {
      type: Boolean,
      default: false,
    },
    via_voice: {
      type: Boolean,
      default: false,
    },
    channel: {
      type: String,
      enum: ["chat", "voice"],
      default: "chat",
    },
    confidence: {
      type: Number,
      default: null,
    },
    call_sid: {
      type: String,
      default: "",
    },
    time: {
      type: Date,
      default: Date.now,
    },
  },
  { _id: false }
);

const conversationSchema = new mongoose.Schema(
  {
    awb: { type: String, required: true, index: true },
    ndr_id: { type: String, default: "" },
    ndr_dedupe_key: { type: String, default: "" },
    brand: { type: String, default: "" },
    cod_amount: { type: Number, default: 0 },
    items: { type: [mongoose.Schema.Types.Mixed], default: [] },
    customer_name: { type: String, default: "" },
    customer_name_norm: { type: String, default: "" },
    masked_phone: { type: String, default: "" },
    phone_hash: { type: String, default: "", index: true },
    failure_reason: { type: String, required: true, index: true },
    courier_remark: { type: String, default: "" },
    language: { type: String, default: "en", index: true },
    script: { type: String, default: "roman" },
    status: {
      type: String,
      enum: CONVERSATION_STATUSES,
      default: "in_progress",
      index: true,
    },
    human_takeover: { type: Boolean, default: false },
    opted_out: { type: Boolean, default: false },
    reminder_sent: { type: Boolean, default: false },
    reminder_sent_at: { type: Date, default: null },
    reminder_count: { type: Number, default: 0 },
    failed_attempt_at: { type: Date, default: null },
    first_contacted_at: { type: Date, default: null },
    reach_time_min: { type: Number, default: null },
    state: { type: String, default: "awaiting_customer" },
    pending_outcome: { type: mongoose.Schema.Types.Mixed, default: null },
    messages: { type: [messageSchema], default: [] },
    outcome: { type: mongoose.Schema.Types.Mixed, default: null },
    idempotency_keys: { type: mongoose.Schema.Types.Mixed, default: {} },
    tms_api_key: { type: String, default: "" },
    cost_tracked: { type: Boolean, default: false },
    call_sid: { type: String, default: "", index: true },
    call_status: { type: String, default: "" },
    call_outcome: { type: String, default: "" },
    call_duration: { type: Number, default: null },
    call_started_at: { type: Date, default: null },
    call_ended_at: { type: Date, default: null },
    call_phone_last4: { type: String, default: "" },
    voice_empty_count: { type: Number, default: 0 },
    voice_status: { type: String, default: "" },
    voice_scheduled_at: { type: Date, default: null },
    voice_cancelled_reason: { type: String, default: "" },
    voice_idempotency_key: { type: String, default: "" },
    voice_call_claimed: { type: Boolean, default: false },
    tms_sync_pending: { type: Boolean, default: false },
    is_demo_seeded: { type: Boolean, default: false },
    voice_state: { type: mongoose.Schema.Types.Mixed, default: null },
  },
  {
    collection: "conversations",
    timestamps: { createdAt: "created_at", updatedAt: "updated_at" },
  }
);

export const Conversation = mongoose.model("Conversation", conversationSchema);
