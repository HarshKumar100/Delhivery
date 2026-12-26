import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import {
  Activity,
  AlertTriangle,
  CheckCircle2,
  Clock,
  ExternalLink,
  Hand,
  IndianRupee,
  MessageSquare,
  PhoneCall,
  RefreshCw,
  Search,
  Send,
  ShieldAlert,
  TrendingUp,
} from "lucide-react";
import {
  fetchConversationById,
  fetchConversations,
  fetchMetrics,
  releaseToAI,
  sendOpsMessage,
  syncNewNdrs,
  triggerHumanTakeover,
  triggerVoiceCall,
} from "../api/client";

const STATUS_BADGE = {
  in_progress: "bg-sky-50 text-sky-700 border-sky-200",
  rescheduled: "bg-emerald-50 text-emerald-700 border-emerald-200",
  address_updated: "bg-emerald-50 text-emerald-700 border-emerald-200",
  prepaid_switch: "bg-teal-50 text-teal-700 border-teal-200",
  rto_confirmed: "bg-rose-50 text-rose-700 border-rose-200",
  opted_out: "bg-slate-100 text-slate-600 border-slate-300",
  human_takeover: "bg-amber-50 text-amber-800 border-amber-200",
};

const REASON_LABEL = {
  CUSTOMER_NOT_REACHABLE: "customer not reachable",
  ADDRESS_ISSUE: "address issue",
  FUTURE_DELIVERY_REQUESTED: "customer asked to deliver later",
  CUSTOMER_REFUSED: "customer refused delivery",
  COD_NOT_READY: "cash not ready",
};

function formatDurationHuman(minutes) {
  if (minutes === null || minutes === undefined) return "—";
  const total = Math.round(Number(minutes));
  if (Number.isNaN(total)) return "—";
  if (total < 60) return `${total}m`;
  const hrs = Math.floor(total / 60);
  const mins = total % 60;
  return mins > 0 ? `${hrs}h ${mins}m` : `${hrs}h`;
}

function formatTimelineEvent(ev) {
  const d = ev.details || {};
  switch (ev.event_type) {
    case "ndr_received": {
      const reason = REASON_LABEL[d.reason_code] || "delivery attempt failed";
      return { title: `Delivery failed: ${reason}`, sub: null };
    }
    case "ndr_picked_up": {
      const reason = REASON_LABEL[d.reason_code] || "delivery attempt failed";
      const reach = d.reach_time_min != null ? ` • reached in ${d.reach_time_min}m` : "";
      return { title: "Delivery failed, agent picked up order from TMS", sub: `${reason}${reach}` };
    }
    case "message_sent": {
      if (d.sender === "ops") return { title: "Ops team sent a message", sub: null };
      if (d.type === "reminder") return { title: "Reminder sent, customer had not replied", sub: null };
      return { title: "Agent sent a message", sub: null };
    }
    case "reminder_sent":
      return { title: "Reminder sent, customer had not replied", sub: null };
    case "customer_replied":
      return {
        title: d.via_voice ? "Customer replied by voice" : "Customer replied",
        sub: null,
      };
    case "outcome_confirmed": {
      if (d.action === "reattempt") {
        return {
          title: "Customer confirmed re-attempt",
          sub: `${d.date || ""} (${d.slot || ""} slot)`.trim(),
        };
      }
      if (d.action === "address_update") {
        return {
          title: "Customer confirmed new address",
          sub: d.pincode ? `Pincode ${d.pincode}${d.city ? `, ${d.city}` : ""}` : null,
        };
      }
      if (d.action === "prepaid") {
        return { title: "Customer confirmed switch to prepaid", sub: null };
      }
      if (d.action === "rto") {
        return { title: "Customer confirmed return (RTO)", sub: null };
      }
      return { title: "Customer confirmed the outcome", sub: null };
    }
    case "pincode_checked":
      return {
        title: `Pincode ${d.pincode || ""} checked: ${d.serviceable ? "serviceable" : "not serviceable"}`.trim(),
        sub: d.tms_city ? `Area: ${d.tms_city}` : null,
      };
    case "pincode_city_mismatch":
      return {
        title: d.locality
          ? `Pincode ${d.given_pincode || ""} does not match ${d.locality}`
          : `Pincode ${d.pincode || ""} does not match city ${d.customer_city || ""}`,
        sub: d.expected_pincode
          ? `Expected pincode: ${d.expected_pincode}`
          : d.tms_city
            ? `Pincode belongs to ${d.tms_city}`
            : null,
      };
    case "tms_write_started":
      return { title: "Saving to TMS...", sub: null };
    case "tms_write_succeeded":
      return { title: "Saved to TMS successfully", sub: null };
    case "tms_write_skipped_duplicate":
      return { title: "Already saved in TMS, no second write needed", sub: null };
    case "tms_write_retried":
      return {
        title: "Retrying TMS save",
        sub: d.attempt ? `Attempt ${d.attempt}` : null,
      };
    case "tms_write_failed":
      return { title: "TMS save failed, will retry", sub: null };
    case "opted_out":
    case "opt_out_received":
      return { title: "Customer asked to stop messages", sub: null };
    case "human_takeover":
      return { title: "Ops team took over this chat", sub: null };
    case "ai_resumed":
      return { title: "Handed back to AI agent", sub: null };
    case "voice_call_scheduled":
      return {
        title: "Auto voice call scheduled (if no reply)",
        sub: d.delay_seconds ? `Triggers after ${d.delay_seconds}s` : null,
      };
    case "voice_call_initiated":
      return {
        title: d.auto ? "Auto outbound voice call initiated" : "Outbound voice call initiated",
        sub: d.phone_last4 ? `Phone ending ••••${d.phone_last4}` : null,
      };
    case "voice_no_input":
      return { title: "Voice call ended: no speech input received", sub: null };
    case "tms_write_pending_retry":
      return { title: "Confirmed with customer; TMS sync queued for retry", sub: null };
    default:
      return { title: "Activity recorded", sub: null };
  }
}

function formatOutcomeSummary(outcome) {
  if (!outcome) return "";
  if (outcome.action === "reattempt") {
    return `Re-attempt scheduled for ${outcome.date} (${outcome.slot} slot)`;
  }
  if (outcome.action === "address_update") {
    return `Address updated: ${outcome.line1}, near ${outcome.landmark}, ${outcome.city} - ${outcome.pincode}`;
  }
  if (outcome.action === "prepaid") {
    return "Switched payment mode to Prepaid";
  }
  if (outcome.action === "rto") {
    return "Order cancelled and marked for Return (RTO)";
  }
  return "Outcome recorded";
}

function formatDateTime(iso) {
  if (!iso) return "";
  try {
    return new Date(iso).toLocaleString([], {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  } catch {
    return "";
  }
}

function formatMedianSubtitle(metrics) {
  if (!metrics) return "Target < 2h";
  const counted = metrics.median_counted || 0;
  const stale = metrics.stale_excluded_count || 0;
  if (counted === 0 && stale === 0) {
    return "No resolved chats yet • Target < 2h";
  }
  if (counted === 0 && stale > 0) {
    return `No active resolved chats (${stale} stale excluded) • Target < 2h`;
  }
  const chatWord = counted === 1 ? "chat" : "chats";
  const stalePart = stale > 0 ? `, ${stale} stale excluded` : "";
  return `Median of ${counted} resolved ${chatWord}${stalePart} • Target < 2h`;
}

function MetricCard({ label, value, sub, icon: Icon, valueClassName = "text-slate-900" }) {
  return (
    <div className="bg-white border border-slate-200 rounded-xl p-4 shadow-sm">
      <div className="flex items-center justify-between text-slate-500 text-xs font-medium mb-2">
        <span>{label}</span>
        <Icon className="w-4 h-4 text-slate-400" />
      </div>
      <div className={`text-2xl font-semibold tabular-nums ${valueClassName}`}>{value}</div>
      {sub && <div className="text-xs text-slate-500 mt-1">{sub}</div>}
    </div>
  );
}

function formatCostCard(metrics) {
  if (!metrics) {
    return { value: "—", sub: "Target < INR 10", valueClassName: "text-slate-900" };
  }
  const calls = metrics.total_ai_calls || 0;
  const tokens = metrics.total_tokens || 0;
  const rescued = metrics.tracked_rescued_count || 0;
  const tracked = metrics.cost_tracked_count || 0;
  const untracked = metrics.untracked_count || 0;

  if (!metrics.price_configured) {
    return {
      value: "Not configured",
      sub: `${calls} AI calls • ${tokens} tokens • Set Groq price in server/.env`,
      valueClassName: "text-amber-700 text-lg",
    };
  }

  const totalCost = Number(metrics.total_cost_inr || 0);
  const trackedNote = untracked > 0 ? ` • Cost tracked for ${tracked} chats` : "";
  const unpricedCalls = metrics.unpriced_calls || 0;
  const unpricedNote = unpricedCalls > 0 ? ` • ${unpricedCalls} calls unpriced` : "";

  if (metrics.cost_per_rescued_inr == null || rescued === 0) {
    return {
      value: "—",
      sub: `Total INR ${totalCost.toFixed(2)}, ${calls} AI calls, 0 rescued${unpricedNote}${trackedNote}`,
      valueClassName: "text-slate-900",
    };
  }

  const perRescued = Number(metrics.cost_per_rescued_inr);
  const isOverTarget = perRescued > 10;
  return {
    value: `INR ${perRescued.toFixed(2)}`,
    sub: `Total INR ${totalCost.toFixed(2)}, ${calls} AI calls, ${rescued} rescued, Target < INR 10${unpricedNote}${trackedNote}`,
    valueClassName: isOverTarget ? "text-red-600" : "text-slate-900",
  };
}

export default function OpsConsole() {
  const [metrics, setMetrics] = useState(null);
  const [conversations, setConversations] = useState([]);
  const [selectedId, setSelectedId] = useState(null);
  const [selectedConv, setSelectedConv] = useState(null);
  const [selectedAiUsage, setSelectedAiUsage] = useState(null);
  const [timeline, setTimeline] = useState([]);

  const [searchAwb, setSearchAwb] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [reasonFilter, setReasonFilter] = useState("");
  const [langFilter, setLangFilter] = useState("");

  const [opsText, setOpsText] = useState("");
  const [voicePhone, setVoicePhone] = useState("");
  const [callingVoice, setCallingVoice] = useState(false);
  const [voiceCallNotice, setVoiceCallNotice] = useState("");
  const [voiceCallError, setVoiceCallError] = useState("");
  const [loadingList, setLoadingList] = useState(true);
  const [busyAction, setBusyAction] = useState(false);
  const [error, setError] = useState("");

  const loadDashboard = async (silent = false) => {
    if (!silent) setLoadingList(true);
    try {
      const params = {};
      if (statusFilter) params.status = statusFilter;
      if (reasonFilter) params.failure_reason = reasonFilter;
      if (langFilter) params.language = langFilter;
      if (searchAwb.trim()) params.awb = searchAwb.trim();

      const [mData, cData] = await Promise.all([
        fetchMetrics(),
        fetchConversations(params),
      ]);
      setMetrics(mData);
      const list = cData.conversations || [];
      setConversations(list);
      if (!selectedId && list.length > 0) {
        setSelectedId(list[0]._id);
      }
      setError("");
    } catch (err) {
      if (!silent) setError(err.response?.data?.error || "Failed to load Ops Console data");
    } finally {
      if (!silent) setLoadingList(false);
    }
  };

  const loadSelectedDetail = async (id) => {
    if (!id) {
      setSelectedConv(null);
      setSelectedAiUsage(null);
      setTimeline([]);
      return;
    }
    try {
      const data = await fetchConversationById(id);
      setSelectedConv(data.conversation);
      setSelectedAiUsage(data.ai_usage || null);
      setTimeline(data.timeline || []);
    } catch (err) {
      setError(err.response?.data?.error || "Failed to load conversation details");
    }
  };

  useEffect(() => {
    loadDashboard(false);
  }, [statusFilter, reasonFilter, langFilter, searchAwb]);

  useEffect(() => {
    loadSelectedDetail(selectedId);
  }, [selectedId]);

  // Live refresh every 5 seconds
  useEffect(() => {
    const timer = setInterval(() => {
      loadDashboard(true);
      if (selectedId) loadSelectedDetail(selectedId);
    }, 5000);
    return () => clearInterval(timer);
  }, [selectedId, statusFilter, reasonFilter, langFilter, searchAwb]);

  const handleToggleTakeover = async () => {
    if (!selectedId || !selectedConv || busyAction) return;
    setBusyAction(true);
    try {
      if (selectedConv.human_takeover) {
        await releaseToAI(selectedId);
      } else {
        await triggerHumanTakeover(selectedId);
      }
      await Promise.all([loadDashboard(true), loadSelectedDetail(selectedId)]);
    } catch (err) {
      setError(err.response?.data?.error || "Failed to update takeover status");
    } finally {
      setBusyAction(false);
    }
  };

  const handleSendOps = async (e) => {
    e.preventDefault();
    const text = opsText.trim();
    if (!selectedId || !text || busyAction) return;
    setBusyAction(true);
    try {
      await sendOpsMessage(selectedId, text);
      setOpsText("");
      await Promise.all([loadDashboard(true), loadSelectedDetail(selectedId)]);
    } catch (err) {
      setError(err.response?.data?.error || "Failed to send ops message");
    } finally {
      setBusyAction(false);
    }
  };

  const handleStartVoiceCall = async (e) => {
    e.preventDefault();
    if (!selectedConv?.awb || callingVoice) return;
    const phone = voicePhone.trim();
    setVoiceCallError("");
    setVoiceCallNotice("");
    if (!/^\+[1-9]\d{6,14}$/.test(phone)) {
      setVoiceCallError("Enter a valid E.164 number like +919876543210");
      return;
    }
    setCallingVoice(true);
    try {
      const res = await triggerVoiceCall(selectedConv.awb, phone);
      setVoiceCallNotice(`Call ${res.call_status || "initiated"} (••••${res.call_phone_last4 || phone.slice(-4)})`);
      await Promise.all([loadDashboard(true), loadSelectedDetail(selectedId)]);
    } catch (err) {
      setVoiceCallError(err.response?.data?.error || "Failed to start voice call");
    } finally {
      setCallingVoice(false);
    }
  };

  return (
    <div className="min-h-screen lg:h-screen lg:overflow-hidden bg-slate-50 text-slate-900 flex flex-col">
      {/* Top Bar */}
      <header className="bg-white border-b border-slate-200 px-6 py-3.5 flex items-center justify-between">
        <div className="flex items-center gap-3">
          <div className="w-8 h-8 rounded-lg bg-slate-900 text-white flex items-center justify-center font-bold text-sm">
            D
          </div>
          <div>
            <h1 className="text-base font-semibold text-slate-900">
              Delhivery NDR Rescue — Ops Console
            </h1>
            <p className="text-xs text-slate-500">
              Live COD NDR Monitoring, AI Resolution & Human Takeover
            </p>
          </div>
        </div>
        <button
          onClick={async () => {
            try {
              await syncNewNdrs();
            } catch {
              // ignore sync failure and still refresh existing DB list
            }
            loadDashboard(false);
            if (selectedId) loadSelectedDetail(selectedId);
          }}
          className="inline-flex items-center gap-1.5 px-3 py-1.5 text-xs font-medium bg-white border border-slate-300 rounded-lg hover:bg-slate-50 text-slate-700"
        >
          <RefreshCw className="w-3.5 h-3.5" />
          Sync &amp; Refresh
        </button>
      </header>

      <div className="p-6 space-y-5 max-w-[1600px] w-full mx-auto flex-1 flex flex-col min-h-0">
        {error && (
          <div className="bg-red-50 border border-red-200 text-red-700 text-xs px-4 py-2.5 rounded-lg">
            {error}
          </div>
        )}

        {/* Metrics Row */}
        <section className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-4">
          <MetricCard
            label="Contacted"
            value={metrics ? metrics.contacted : "—"}
            sub="Total NDR chats"
            icon={MessageSquare}
          />
          <MetricCard
            label="Resolved"
            value={metrics ? metrics.resolved : "—"}
            sub={metrics ? `${metrics.rescued} rescued` : ""}
            icon={CheckCircle2}
          />
          <MetricCard
            label="Rescued %"
            value={metrics ? `${metrics.rescued_pct}%` : "—"}
            sub="Reattempt / Address / Prepaid"
            icon={TrendingUp}
          />
          <MetricCard
            label="RTO %"
            value={metrics ? `${metrics.rto_pct}%` : "—"}
            sub={metrics ? `${metrics.rto_count} confirmed RTO` : ""}
            icon={AlertTriangle}
          />
          <MetricCard
            label="Median Time to Resolve"
            value={metrics ? formatDurationHuman(metrics.median_time_to_resolve_min) : "—"}
            sub={formatMedianSubtitle(metrics)}
            icon={Clock}
          />
          {(() => {
            const costCard = formatCostCard(metrics);
            return (
              <MetricCard
                label="Cost per Rescued Shipment"
                value={costCard.value}
                sub={costCard.sub}
                icon={IndianRupee}
                valueClassName={costCard.valueClassName}
              />
            );
          })()}
        </section>

        {/* Main 3-Column Workspace: List | Chat | Timeline */}
        <section className="grid grid-cols-1 lg:grid-cols-12 gap-4 flex-1 min-h-0">
          {/* Left: Conversation List + Filters */}
          <div className="lg:col-span-4 bg-white border border-slate-200 rounded-xl shadow-sm flex flex-col overflow-hidden min-h-[400px] lg:min-h-0 lg:h-full">
            <div className="p-3 border-b border-slate-200 space-y-2.5 bg-slate-50/60 shrink-0">
              <div className="relative">
                <Search className="w-4 h-4 text-slate-400 absolute left-3 top-2.5" />
                <input
                  type="text"
                  value={searchAwb}
                  onChange={(e) => setSearchAwb(e.target.value)}
                  placeholder="Search by AWB..."
                  className="w-full pl-9 pr-3 py-1.5 text-sm bg-white border border-slate-300 rounded-lg focus:outline-none focus:border-slate-500"
                />
              </div>
              <div className="grid grid-cols-3 gap-2">
                <select
                  value={statusFilter}
                  onChange={(e) => setStatusFilter(e.target.value)}
                  className="text-xs bg-white border border-slate-300 rounded-lg px-2 py-1.5 text-slate-700"
                >
                  <option value="">All Status</option>
                  <option value="in_progress">In Progress</option>
                  <option value="rescheduled">Rescheduled</option>
                  <option value="address_updated">Address Updated</option>
                  <option value="prepaid_switch">Prepaid Switch</option>
                  <option value="rto_confirmed">RTO Confirmed</option>
                  <option value="human_takeover">Human Takeover</option>
                  <option value="opted_out">Opted Out</option>
                </select>
                <select
                  value={reasonFilter}
                  onChange={(e) => setReasonFilter(e.target.value)}
                  className="text-xs bg-white border border-slate-300 rounded-lg px-2 py-1.5 text-slate-700"
                >
                  <option value="">All Reasons</option>
                  <option value="CUSTOMER_NOT_REACHABLE">Not Reachable</option>
                  <option value="ADDRESS_ISSUE">Address Issue</option>
                  <option value="FUTURE_DELIVERY_REQUESTED">Future Delivery</option>
                  <option value="CUSTOMER_REFUSED">Refused</option>
                  <option value="COD_NOT_READY">COD Not Ready</option>
                </select>
                <select
                  value={langFilter}
                  onChange={(e) => setLangFilter(e.target.value)}
                  className="text-xs bg-white border border-slate-300 rounded-lg px-2 py-1.5 text-slate-700"
                >
                  <option value="">All Lang</option>
                  <option value="en">English</option>
                  <option value="hinglish">Hinglish</option>
                  <option value="hi">Hindi</option>
                  <option value="ta">Tamil</option>
                </select>
              </div>
            </div>

            <div className="flex-1 min-h-0 overflow-y-scroll divide-y divide-slate-100">
              {loadingList && conversations.length === 0 && (
                <div className="p-6 text-center text-xs text-slate-500">Loading conversations...</div>
              )}
              {!loadingList && conversations.length === 0 && (
                <div className="p-6 text-center text-xs text-slate-500">No conversations match filters.</div>
              )}
              {conversations.map((c) => {
                const isSelected = c._id === selectedId;
                const badgeClass = STATUS_BADGE[c.status] || STATUS_BADGE.in_progress;
                return (
                  <button
                    key={c._id}
                    onClick={() => setSelectedId(c._id)}
                    className={`w-full text-left px-4 py-3 transition-colors hover:bg-slate-50 ${isSelected ? "bg-slate-100/90 border-l-2 border-l-slate-900" : ""
                      }`}
                  >
                    <div className="flex items-center justify-between gap-2 mb-1">
                      <span className="font-mono text-xs font-semibold text-slate-900">
                        {c.awb}
                      </span>
                      <div className="flex items-center gap-1.5">
                        {c.reminder_sent && (
                          <span className="text-[10px] font-medium px-1.5 py-0.5 rounded bg-amber-50 text-amber-700 border border-amber-200">
                            Reminded
                          </span>
                        )}
                        <span className={`text-[11px] font-medium px-2 py-0.5 rounded-full border ${badgeClass}`}>
                          {c.status?.replace("_", " ")}
                        </span>
                      </div>
                    </div>
                    <div className="flex items-center justify-between text-xs text-slate-600">
                      <span className="truncate">
                        {c.customer_name || "Customer"} • {c.masked_phone}
                      </span>
                      <span className="uppercase text-[10px] font-semibold text-slate-400">
                        {c.language}{c.script ? ` • ${c.script}` : ""}
                      </span>
                    </div>
                    <div className="text-[11px] text-slate-400 mt-1 truncate">
                      {c.failure_reason} {c.brand ? `• ${c.brand}` : ""}
                    </div>
                  </button>
                );
              })}
            </div>
          </div>

          {/* Center: Full Chat + Human Takeover + Ops Input */}
          <div className="lg:col-span-5 bg-white border border-slate-200 rounded-xl shadow-sm flex flex-col overflow-hidden min-h-[480px] lg:min-h-0 lg:h-full">
            {!selectedConv ? (
              <div className="flex-1 flex items-center justify-center text-sm text-slate-400 p-6">
                Select a conversation to view chat and take action.
              </div>
            ) : (
              <>
                <div className="px-4 py-3 border-b border-slate-200 flex items-center justify-between gap-2 bg-slate-50/60">
                  <div className="min-w-0">
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-sm font-semibold text-slate-900">
                        {selectedConv.awb}
                      </span>
                      <Link
                        to={`/chat/${selectedConv.awb}`}
                        target="_blank"
                        className="text-xs text-slate-500 hover:text-slate-900 inline-flex items-center gap-1"
                        title="Open customer chat view"
                      >
                        <ExternalLink className="w-3.5 h-3.5" />
                      </Link>
                      {selectedConv.reach_time_min != null && (
                        <span
                          className={`text-[10px] font-medium px-2 py-0.5 rounded-full border ${selectedConv.reach_time_min <= 30
                            ? "bg-emerald-50 text-emerald-700 border-emerald-200"
                            : "bg-amber-50 text-amber-700 border-amber-200"
                            }`}
                          title="Time from failed attempt to first agent message (Target < 30m)"
                        >
                          Reached in {selectedConv.reach_time_min}m
                        </span>
                      )}
                    </div>
                    <p className="text-xs text-slate-500 truncate">
                      {selectedConv.customer_name} ({selectedConv.masked_phone}) • {selectedConv.brand} • ₹{selectedConv.cod_amount || 0} • {selectedConv.language}/{selectedConv.script || "roman"}
                      {selectedAiUsage ? (
                        <span className="ml-1.5 text-slate-600 font-medium">
                          • AI: {selectedAiUsage.calls} calls, {selectedAiUsage.total_tokens} tok
                          {selectedAiUsage.price_configured && selectedAiUsage.cost_inr != null
                            ? `, INR ${Number(selectedAiUsage.cost_inr).toFixed(3)}`
                            : " (price not configured)"}
                          {selectedAiUsage.unpriced_calls > 0
                            ? ` • ${selectedAiUsage.unpriced_calls} unpriced`
                            : ""}
                        </span>
                      ) : null}
                    </p>
                  </div>
                  <button
                    onClick={handleToggleTakeover}
                    disabled={busyAction}
                    className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium shrink-0 transition-colors ${selectedConv.human_takeover
                      ? "bg-amber-100 text-amber-900 border border-amber-300 hover:bg-amber-200"
                      : "bg-slate-900 text-white hover:bg-slate-800"
                      }`}
                    title={selectedConv.human_takeover ? "Click to hand chat back to AI" : "Click to take over from AI"}
                  >
                    <Hand className="w-3.5 h-3.5" />
                    {selectedConv.human_takeover ? "Taken Over • Resume AI" : "Human Takeover"}
                  </button>
                </div>

                {/* Voice Call Bar */}
                <div className="px-4 py-2 border-b border-slate-200 bg-white flex flex-wrap items-center justify-between gap-2">
                  <form onSubmit={handleStartVoiceCall} className="flex items-center gap-2 flex-wrap">
                    <span className="text-[11px] font-semibold text-slate-700 inline-flex items-center gap-1">
                      <PhoneCall className="w-3.5 h-3.5 text-slate-500" />
                      Voice Call
                    </span>
                    <input
                      type="tel"
                      value={voicePhone}
                      onChange={(e) => {
                        setVoicePhone(e.target.value);
                        if (voiceCallError) setVoiceCallError("");
                      }}
                      placeholder="+91XXXXXXXXXX"
                      className="w-36 px-2.5 py-1 text-xs bg-slate-50 border border-slate-300 rounded-md focus:outline-none focus:border-slate-500 font-mono"
                    />
                    <button
                      type="submit"
                      disabled={callingVoice}
                      className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md text-xs font-medium bg-emerald-600 text-white hover:bg-emerald-700 disabled:opacity-50"
                    >
                      <PhoneCall className="w-3 h-3" />
                      {callingVoice ? "Calling..." : "Call Customer"}
                    </button>
                  </form>
                  <div className="flex items-center gap-2 text-[11px] flex-wrap">
                    {selectedConv.voice_status === "scheduled" && (
                      <span className="px-2 py-0.5 rounded bg-sky-50 text-sky-700 border border-sky-200 font-medium">
                        {(() => {
                          const ms = selectedConv.voice_scheduled_at ? new Date(selectedConv.voice_scheduled_at).getTime() - Date.now() : 0;
                          return ms > 0 ? `Auto-call in ${Math.ceil(ms / 1000)}s` : "Auto-call scheduled";
                        })()}
                      </span>
                    )}
                    {selectedConv.voice_status === "calling" && (
                      <span className="px-2 py-0.5 rounded bg-amber-50 text-amber-800 border border-amber-200 font-medium">
                        Calling...
                      </span>
                    )}
                    {selectedConv.voice_status === "not_configured" && (
                      <span className="px-2 py-0.5 rounded bg-slate-100 text-slate-600 border border-slate-200 font-medium">
                        Voice: Not configured
                      </span>
                    )}
                    {selectedConv.call_status && (
                      <span className="px-2 py-0.5 rounded bg-slate-100 text-slate-700 border border-slate-200 font-medium">
                        Call: {selectedConv.call_status}
                      </span>
                    )}
                    {selectedConv.call_outcome && (
                      <span className="px-2 py-0.5 rounded bg-emerald-50 text-emerald-700 border border-emerald-200 font-medium">
                        Outcome: {selectedConv.call_outcome}
                      </span>
                    )}
                    {selectedConv.tms_sync_pending && (
                      <span className="px-2 py-0.5 rounded bg-amber-50 text-amber-800 border border-amber-200 font-medium">
                        TMS sync pending
                      </span>
                    )}
                    {selectedConv.voice_state && (selectedConv.voice_state.date || selectedConv.voice_state.pincode) && (
                      <span className="px-2 py-0.5 rounded bg-slate-50 text-slate-700 border border-slate-200">
                        {[
                          selectedConv.voice_state.address_line,
                          selectedConv.voice_state.area,
                          selectedConv.voice_state.city,
                          selectedConv.voice_state.pincode,
                          selectedConv.voice_state.date,
                          selectedConv.voice_state.slot,
                        ].filter(Boolean).join(" • ")}
                      </span>
                    )}
                    {voiceCallNotice && <span className="text-emerald-700 font-medium">{voiceCallNotice}</span>}
                    {voiceCallError && <span className="text-red-600 font-medium">{voiceCallError}</span>}
                  </div>
                </div>

                <div className="flex-1 min-h-0 overflow-y-auto p-4 space-y-3 bg-slate-50/40">
                  {(selectedConv.messages || []).map((m, idx) => {
                    const isCustomer = m.sender === "customer";
                    const isOps = m.sender === "ops";
                    return (
                      <div
                        key={idx}
                        className={`flex flex-col ${isCustomer ? "items-start" : "items-end"}`}
                      >
                        <span className="text-[10px] font-medium uppercase tracking-wide text-slate-400 mb-0.5 px-1 flex items-center gap-1.5">
                          <span>{m.sender}</span>
                          {(m.via_voice || m.channel === "voice") && (
                            <span className="bg-emerald-100 text-emerald-800 px-1.5 py-0.2 rounded text-[9px] font-semibold">
                              Voice
                            </span>
                          )}
                        </span>
                        <div
                          className={`max-w-[85%] rounded-xl px-3.5 py-2 text-sm shadow-sm ${isCustomer
                            ? "bg-white border border-slate-200 text-slate-900"
                            : isOps
                              ? "bg-amber-50 border border-amber-200 text-slate-900"
                              : "bg-slate-900 text-white"
                            }`}
                        >
                          <p className="whitespace-pre-wrap">{m.text}</p>
                          <div className={`text-[10px] mt-1 ${isCustomer || isOps ? "text-slate-400" : "text-slate-300"}`}>
                            {formatDateTime(m.time)}
                          </div>
                        </div>
                      </div>
                    );
                  })}
                </div>

                <form onSubmit={handleSendOps} className="p-3 border-t border-slate-200 bg-white flex items-center gap-2">
                  <input
                    type="text"
                    value={opsText}
                    onChange={(e) => setOpsText(e.target.value)}
                    placeholder="Send ops message to customer..."
                    disabled={busyAction}
                    className="flex-1 border border-slate-300 rounded-lg px-3 py-2 text-sm focus:outline-none focus:border-slate-500"
                  />
                  <button
                    type="submit"
                    disabled={!opsText.trim() || busyAction}
                    className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg bg-amber-600 text-white text-sm font-medium hover:bg-amber-700 disabled:opacity-40"
                  >
                    <Send className="w-4 h-4" />
                    Send Ops
                  </button>
                </form>
              </>
            )}
          </div>

          {/* Right: Event Timeline */}
          <div className="lg:col-span-3 bg-white border border-slate-200 rounded-xl shadow-sm flex flex-col overflow-hidden min-h-[400px] lg:min-h-0 lg:h-full">
            <div className="px-4 py-3 border-b border-slate-200 bg-slate-50/60 flex items-center gap-2">
              <Activity className="w-4 h-4 text-slate-500" />
              <h2 className="text-sm font-semibold text-slate-900">Event Timeline</h2>
            </div>
            <div className="flex-1 min-h-0 overflow-y-auto p-4 space-y-3">
              {!selectedConv ? (
                <div className="text-xs text-slate-400">Select a conversation to view events.</div>
              ) : timeline.length === 0 ? (
                <div className="text-xs text-slate-400">No events recorded yet.</div>
              ) : (
                timeline.map((ev) => {
                  const formatted = formatTimelineEvent(ev);
                  return (
                    <div key={ev._id} className="relative pl-4 border-l-2 border-slate-200 pb-2">
                      <div className="w-2 h-2 rounded-full bg-slate-500 absolute -left-[5px] top-1.5" />
                      <div className="text-xs font-medium text-slate-800">
                        {formatted.title}
                      </div>
                      {formatted.sub && (
                        <div className="text-[11px] text-slate-600 mt-0.5">
                          {formatted.sub}
                        </div>
                      )}
                      <div className="text-[11px] text-slate-400 mt-0.5">
                        {formatDateTime(ev.created_at)}
                      </div>
                    </div>
                  );
                })
              )}

              {selectedConv?.outcome && (
                <div className="mt-4 p-3 rounded-lg bg-emerald-50 border border-emerald-200">
                  <div className="flex items-center gap-1.5 text-xs font-semibold text-emerald-800 mb-1">
                    <ShieldAlert className="w-3.5 h-3.5" />
                    Final Outcome
                  </div>
                  <p className="text-xs text-emerald-900 leading-relaxed">
                    {formatOutcomeSummary(selectedConv.outcome)}
                  </p>
                </div>
              )}
            </div>
          </div>
        </section>
      </div>
    </div>
  );
}
