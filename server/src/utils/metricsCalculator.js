export const RESCUED_STATUSES = ["rescheduled", "address_updated", "prepaid_switch"];
export const RESOLVED_STATUSES = [...RESCUED_STATUSES, "rto_confirmed"];
export const STALE_THRESHOLD_MIN = 120; // 2 hours

/**
 * Compute live Ops Console metrics from MongoDB conversation documents.
 * Excludes resolved conversations > 2 hours from median calculation (stale customer wait)
 * while still counting them in contacted, resolved, rescued, and RTO totals.
 */
export function modelToEnvPrefix(model) {
  const norm = String(model || "")
    .toUpperCase()
    .replace(/[^A-Z0-9]+/g, "_")
    .replace(/^_|_$/g, "");
  return `GROQ_PRICE_${norm}`;
}

export function calculateCallSetUsage(calls = [], pricing = null) {
  const usdToInr = Number(pricing?.usdToInr || 0);
  const models = pricing?.models || {};
  const anyModelConfigured =
    usdToInr > 0 &&
    Object.values(models).some((m) => Number(m?.inUsd || 0) > 0 && Number(m?.outUsd || 0) > 0);

  let totalCalls = 0;
  let totalInputTokens = 0;
  let totalOutputTokens = 0;
  let unknownTokenCalls = 0;
  let pricedCalls = 0;
  let unpricedCalls = 0;
  let totalUsd = 0;

  for (const call of calls) {
    totalCalls += 1;
    const prefix = modelToEnvPrefix(call.model);
    const mp = models[prefix];
    const hasModelPrice =
      usdToInr > 0 && mp && Number(mp.inUsd || 0) > 0 && Number(mp.outUsd || 0) > 0;

    if (call.input_tokens != null && call.output_tokens != null) {
      const inTok = Number(call.input_tokens) || 0;
      const outTok = Number(call.output_tokens) || 0;
      totalInputTokens += inTok;
      totalOutputTokens += outTok;
      if (hasModelPrice) {
        totalUsd += (inTok / 1_000_000) * Number(mp.inUsd) + (outTok / 1_000_000) * Number(mp.outUsd);
        pricedCalls += 1;
      } else {
        unpricedCalls += 1;
      }
    } else {
      unknownTokenCalls += 1;
      if (!hasModelPrice) {
        unpricedCalls += 1;
      }
    }
  }

  const totalTokens = totalInputTokens + totalOutputTokens;
  const totalCostInr = anyModelConfigured ? Number((totalUsd * usdToInr).toFixed(4)) : null;

  return {
    price_configured: anyModelConfigured,
    calls: totalCalls,
    input_tokens: totalInputTokens,
    output_tokens: totalOutputTokens,
    total_tokens: totalTokens,
    unknown_token_calls: unknownTokenCalls,
    priced_calls: pricedCalls,
    unpriced_calls: unpricedCalls,
    cost_inr: totalCostInr,
  };
}

export function computeAiCostMetrics(conversations, aiCalls = [], pricing = null) {
  const convIdsWithAi = new Set(aiCalls.map((a) => String(a.conversation_id || "")));
  const trackedConvs = conversations.filter(
    (c) => c.cost_tracked === true || convIdsWithAi.has(String(c._id || ""))
  );
  const trackedIds = new Set(trackedConvs.map((c) => String(c._id || "")));
  const untrackedCount = Math.max(0, conversations.length - trackedConvs.length);

  let trackedResolvedCount = 0;
  let trackedRescuedCount = 0;
  for (const c of trackedConvs) {
    if (RESOLVED_STATUSES.includes(c.status)) trackedResolvedCount += 1;
    if (RESCUED_STATUSES.includes(c.status)) trackedRescuedCount += 1;
  }

  const trackedCalls =
    trackedIds.size > 0
      ? aiCalls.filter((call) => trackedIds.has(String(call.conversation_id || "")))
      : [];
  const usage = calculateCallSetUsage(trackedCalls, pricing);

  let costPerContactedInr = null;
  let costPerResolvedInr = null;
  let costPerRescuedInr = null;

  if (usage.price_configured && usage.cost_inr != null) {
    costPerContactedInr =
      trackedConvs.length > 0 ? Number((usage.cost_inr / trackedConvs.length).toFixed(2)) : null;
    costPerResolvedInr =
      trackedResolvedCount > 0 ? Number((usage.cost_inr / trackedResolvedCount).toFixed(2)) : null;
    costPerRescuedInr =
      trackedRescuedCount > 0 ? Number((usage.cost_inr / trackedRescuedCount).toFixed(2)) : null;
  }

  return {
    price_configured: usage.price_configured,
    total_ai_calls: usage.calls,
    total_input_tokens: usage.input_tokens,
    total_output_tokens: usage.output_tokens,
    total_tokens: usage.total_tokens,
    unknown_token_calls: usage.unknown_token_calls,
    priced_calls: usage.priced_calls,
    unpriced_calls: usage.unpriced_calls,
    total_cost_inr: usage.cost_inr,
    cost_per_contacted_inr: costPerContactedInr,
    cost_per_resolved_inr: costPerResolvedInr,
    cost_per_rescued_inr: costPerRescuedInr,
    cost_tracked_count: trackedConvs.length,
    untracked_count: untrackedCount,
    tracked_resolved_count: trackedResolvedCount,
    tracked_rescued_count: trackedRescuedCount,
  };
}

export function computeMetrics(conversations, aiCalls = [], pricing = null) {
  const contacted = conversations.length;
  let resolved = 0;
  let rescued = 0;
  let rtoCount = 0;
  let humanTakeoverCount = 0;
  let optedOutCount = 0;
  let staleExcludedCount = 0;
  const qualifiedMinutes = [];

  for (const c of conversations) {
    if (RESOLVED_STATUSES.includes(c.status)) {
      resolved += 1;
      const startTime =
        c.messages && c.messages.length > 0 && c.messages[0]?.time
          ? c.messages[0].time
          : c.created_at;
      const endTime = c.updated_at;

      if (startTime && endTime) {
        const diffMin = Math.max(0, (new Date(endTime) - new Date(startTime)) / 60000);
        if (diffMin > STALE_THRESHOLD_MIN) {
          staleExcludedCount += 1;
        } else {
          qualifiedMinutes.push(diffMin);
        }
      }
    }
    if (RESCUED_STATUSES.includes(c.status)) rescued += 1;
    if (c.status === "rto_confirmed") rtoCount += 1;
    if (c.status === "human_takeover") humanTakeoverCount += 1;
    if (c.status === "opted_out") optedOutCount += 1;
  }

  const rescuedPct = contacted > 0 ? Number(((rescued / contacted) * 100).toFixed(1)) : 0;
  const rtoPct = contacted > 0 ? Number(((rtoCount / contacted) * 100).toFixed(1)) : 0;

  let medianTimeToResolveMin = null;
  if (qualifiedMinutes.length > 0) {
    qualifiedMinutes.sort((a, b) => a - b);
    const mid = Math.floor(qualifiedMinutes.length / 2);
    const rawMedian =
      qualifiedMinutes.length % 2 !== 0
        ? qualifiedMinutes[mid]
        : (qualifiedMinutes[mid - 1] + qualifiedMinutes[mid]) / 2;
    medianTimeToResolveMin = Math.round(rawMedian);
  }

  return {
    contacted,
    resolved,
    rescued,
    rto_count: rtoCount,
    rescued_pct: rescuedPct,
    rto_pct: rtoPct,
    median_time_to_resolve_min: medianTimeToResolveMin,
    median_counted: qualifiedMinutes.length,
    stale_excluded_count: staleExcludedCount,
    human_takeover_count: humanTakeoverCount,
    opted_out_count: optedOutCount,
    ...computeAiCostMetrics(conversations, aiCalls, pricing),
  };
}
