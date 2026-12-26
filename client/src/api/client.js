import axios from "axios";

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || "http://localhost:5000").replace(/\/$/, "");

export const api = axios.create({
  baseURL: API_BASE_URL,
  timeout: 65000,
});

export async function fetchConversationByAwb(awb) {
  const { data } = await api.get(`/api/conversations/by-awb/${encodeURIComponent(awb)}`);
  return data;
}

export async function sendCustomerMessage(conversationId, text, viaVoice = false) {
  const { data } = await api.post(`/api/conversations/${conversationId}/messages`, {
    text,
    via_voice: viaVoice,
  });
  return data;
}

export async function fetchConversations(params = {}) {
  const { data } = await api.get("/api/conversations", { params });
  return data;
}

export async function syncNewNdrs() {
  const { data } = await api.post("/api/conversations/sync");
  return data;
}

export async function createDemoConversation() {
  const { data } = await api.post("/api/conversations/demo");
  return data;
}

export async function fetchConversationById(id) {
  const { data } = await api.get(`/api/conversations/${id}`);
  return data;
}

export async function fetchMetrics() {
  const { data } = await api.get("/api/metrics");
  return data;
}

export async function triggerHumanTakeover(id) {
  const { data } = await api.post(`/api/conversations/${id}/takeover`);
  return data;
}

export async function releaseToAI(id) {
  const { data } = await api.post(`/api/conversations/${id}/release`);
  return data;
}

export async function sendOpsMessage(id, text) {
  const { data } = await api.post(`/api/conversations/${id}/ops-message`, { text });
  return data;
}

export async function triggerVoiceCall(awb, phone) {
  const { data } = await api.post(`/api/ops/cases/${encodeURIComponent(awb)}/call`, { phone });
  return data;
}
