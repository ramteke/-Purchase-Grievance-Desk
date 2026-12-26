const $ = (id) => document.getElementById(id);
let activeCaseId = null;
let scenarios = [];
let testHarness = false;
let selectedExampleId = null;

function newIdempotencyKey() {
  if (crypto.randomUUID) return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(24));
  return [...bytes].map((value) => value.toString(16).padStart(2, "0")).join("");
}

async function idempotencyKeyFor(scope, payload) {
  let fingerprint;
  try {
    const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(JSON.stringify(payload)));
    fingerprint = [...new Uint8Array(bytes)].map((value) => value.toString(16).padStart(2, "0")).join("");
  } catch { return newIdempotencyKey(); }
  const storageKey = `purchase-grievance-idempotency:${scope}`;
  try {
    const saved = JSON.parse(sessionStorage.getItem(storageKey) || "null");
    if (saved?.fingerprint === fingerprint && typeof saved.key === "string") return saved.key;
    const key = newIdempotencyKey();
    sessionStorage.setItem(storageKey, JSON.stringify({ fingerprint, key }));
    return key;
  } catch {
    return newIdempotencyKey();
  }
}

function clearIdempotencyKey(scope) {
  try { sessionStorage.removeItem(`purchase-grievance-idempotency:${scope}`); } catch { /* Browser storage can be unavailable. */ }
}

function safeText(value) {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function make(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function toast(message) {
  const node = $("toast");
  node.textContent = message;
  node.classList.remove("hidden");
  setTimeout(() => node.classList.add("hidden"), 3500);
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(Array.isArray(data.detail) ? data.detail.join("; ") : data.detail || `Request failed (${response.status})`);
  return data;
}

async function initialize() {
  try {
    const [config, scenarioData] = await Promise.all([api("/api/config"), api("/api/scenarios")]);
    testHarness = Boolean(config.test_harness);
    const providerLabels = { ollama: "OLLAMA", openai: "OPENAI API", chatgpt: "CHATGPT PLAN", deterministic: "DETERMINISTIC · NO MODEL" };
    $("providerBadge").textContent = testHarness
      ? `FAST TEST HARNESS · ${config.example_count} EXAMPLES`
      : `${providerLabels[config.provider] || config.provider.toUpperCase()}${config.model ? ` · ${config.model}` : ""}`;
    $("providerBadge").classList.toggle("live-mode", !testHarness);
    const signInButton = $("chatgptSignIn");
    signInButton.classList.toggle("hidden", config.provider !== "chatgpt");
    if (config.provider === "chatgpt") {
      signInButton.dataset.connected = String(config.connected);
      signInButton.textContent = config.connected ? `Disconnect ChatGPT${config.account ? ` · ${config.account}` : ""}` : "Continue with ChatGPT";
      $("serviceLabel").textContent = config.connected ? "ChatGPT plan · local business data" : "Sign in to enable ChatGPT plan usage";
    } else {
      $("serviceLabel").textContent = testHarness
        ? "Canned responses · no model or backend calls"
        : config.provider === "openai" ? "OpenAI API · local business data" : "Local Ollama · local business data";
    if (!testHarness && config.provider === "deterministic") {
      $("serviceLabel").textContent = "Deterministic rules · no model calls · local business data";
    }
    }
    $("policyEyebrow").textContent = testHarness ? "TEST ONLY · NOT VERIFIED" : "RECOMMENDATION ONLY";
    $("policyText").textContent = testHarness
      ? "This mode returns scripted examples for fast UI/workflow checks. Results are canned, not purchase or policy decisions."
      : "This desk investigates and recommends. It does not issue refunds, reserve stock, or place replacement orders.";
    $("scenarioLabel").textContent = testHarness ? "Example complaint · canned response" : "Example complaint";
    $("scenarioFooter").textContent = testHarness ? `${config.example_count} curated examples · no inference` : "Business data · Asia/Kolkata";
    scenarios = scenarioData.scenarios || [];
    for (const scenario of scenarios) {
      const option = document.createElement("option");
      option.value = scenario.id;
      option.textContent = scenario.name;
      $("scenarioSelect").append(option);
    }
    await refreshCases();
  } catch (error) { toast(error.message); }
}

async function refreshCases() {
  const data = await api("/api/cases");
  const select = $("caseSelect");
  const current = select.value;
  select.replaceChildren(new Option("Select a case…", ""));
  for (const item of data.cases) {
    const title = item.request?.invoice_id || item.case_id;
    select.append(new Option(`${item.case_id} · ${title} · ${item.status}`, item.case_id));
  }
  if (current) select.value = current;
}

function showCompose() {
  activeCaseId = null;
  selectedExampleId = null;
  $("caseSelect").value = "";
  $("scenarioSelect").value = "";
  $("casePanel").classList.add("hidden");
  $("composePanel").classList.remove("hidden");
  $("complaintInput").focus();
}

async function startCase() {
  const complaint = $("complaintInput").value.trim();
  if (!complaint) return toast("Enter a complaint to begin.");
  if (testHarness && !selectedExampleId) return toast("Choose and load one of the preloaded examples first.");
  $("startCase").disabled = true;
  try {
    const payload = { complaint };
    if (testHarness) payload.example_id = selectedExampleId;
    const idempotencyKey = await idempotencyKeyFor("create", payload);
    const result = await api("/api/cases", { method: "POST", headers: { "Idempotency-Key": idempotencyKey }, body: JSON.stringify(payload) });
    clearIdempotencyKey("create");
    activeCaseId = result.case_id;
    await renderCase(result);
    await refreshCases();
    $("caseSelect").value = activeCaseId;
  } catch (error) { toast(error.message); }
  finally { $("startCase").disabled = false; }
}

async function sendMessage() {
  if (!activeCaseId) return;
  const message = $("messageInput").value.trim();
  if (!message) return;
  $("sendMessage").disabled = true;
  try {
    const payload = { message };
    const idempotencyScope = `message:${activeCaseId}`;
    const idempotencyKey = await idempotencyKeyFor(idempotencyScope, payload);
    const result = await api(`/api/cases/${encodeURIComponent(activeCaseId)}/messages`, {
      method: "POST", headers: { "Idempotency-Key": idempotencyKey }, body: JSON.stringify(payload),
    });
    clearIdempotencyKey(idempotencyScope);
    $("messageInput").value = "";
    await renderCase(result);
    await refreshCases();
    $("caseSelect").value = activeCaseId;
  } catch (error) { toast(error.message); }
  finally { $("sendMessage").disabled = false; }
}

async function selectCase(caseId) {
  if (!caseId) return showCompose();
  try {
    activeCaseId = caseId;
    await renderCase(await api(`/api/cases/${encodeURIComponent(caseId)}`));
  } catch (error) { toast(error.message); }
}

function addBubble(parent, role, content) {
  parent.append(make("div", `bubble ${role}`, content));
}

function renderRequest(request = {}) {
  const values = [
    ["Resolution", request.request_type], ["Invoice", request.invoice_id], ["Product", request.product_description],
    ["Product ID", request.product_id], ["Problem", request.reported_problem], ["Quantity", request.quantity],
    ["Delivery phrase", request.delivery_requirement?.original_text], ["Latest delivery", request.delivery_requirement?.latest_delivery_at],
    ["Delivery address", request.delivery_address],
  ];
  const grid = $("requestCard");
  grid.replaceChildren();
  for (const [label, value] of values) {
    const cell = make("div", "data-cell");
    cell.append(make("span", "", label), make("strong", "", safeText(value)));
    grid.append(cell);
  }
}

function renderFindings(final = {}, findings = {}) {
  const cards = [];
  const eligibility = findings.eligibility;
  if (eligibility) {
    cards.push({ label: "Eligibility", value: eligibility.status, tone: eligibility.status === "ELIGIBLE" ? "positive" : eligibility.status === "INELIGIBLE" ? "negative" : "", lines: [
      ...(eligibility.reasons || []), `Quantity assessed: ${eligibility.quantity}`, `Remaining eligible quantity: ${eligibility.remaining_eligible_quantity}`,
    ] });
  }
  const refund = findings.refund_assessment;
  if (refund) cards.push({ label: "Refund assessment", value: refund.disposition, lines: [
    `Assessed amount: ₹${(refund.assessed_amount_paise / 100).toFixed(2)}`, `Gross: ₹${(refund.gross_amount_paise / 100).toFixed(2)}`, refund.basis,
  ] });
  const fulfilment = findings.fulfilment_options;
  if (fulfilment) {
    const options = fulfilment.options || [];
    cards.push({ label: "Replacement options", value: fulfilment.available ? "Stock options found" : "No stock available", tone: fulfilment.available ? "positive" : "negative", lines: options.length ? options.map((item) => `${item.location_id}: ${item.available_quantity} available · estimated ${item.estimated_delivery_at}${item.can_fulfil_quantity ? " · quantity available" : " · insufficient quantity"}`) : ["No locations returned by the backend"] });
  }
  const feasibility = findings.delivery_feasibility;
  if (feasibility) cards.push({ label: "Delivery feasibility", value: feasibility.feasible === null ? "Cannot determine" : feasibility.feasible ? "Estimated to meet deadline" : "Does not meet deadline", tone: feasibility.feasible ? "positive" : feasibility.feasible === false ? "negative" : "", lines: [feasibility.deadline ? `Deadline: ${feasibility.deadline}` : feasibility.reason, ...(feasibility.matching_option_ids || []).map((id) => `Matching location: ${id}`)] });
  const grid = $("findings");
  grid.replaceChildren();
  if (cards.length) {
    for (const card of cards) {
      const node = make("article", "finding-card");
      node.append(make("span", "label", card.label), make("div", `value ${card.tone || ""}`, card.value));
      for (const line of card.lines) node.append(make("p", "", safeText(line)));
      grid.append(node);
    }
  }
  $("findingsSection").classList.toggle("hidden", cards.length === 0);
  const unresolved = final.unresolved_issues || [];
  $("unresolvedList").replaceChildren(...unresolved.map((item) => make("li", "", item)));
  $("unresolvedSection").classList.toggle("hidden", !unresolved.length);
}

async function renderCase(item) {
  $("composePanel").classList.add("hidden");
  $("casePanel").classList.remove("hidden");
  $("caseTitle").textContent = item.case_id;
  const status = (item.status || "IN_PROGRESS").toLowerCase();
  const pill = $("statusPill");
  pill.textContent = (item.status || "IN_PROGRESS").replaceAll("_", " ");
  pill.className = `status-pill ${status}`;
  $("resumeCase").classList.toggle("hidden", !["IN_PROGRESS", "FAILED"].includes(item.status));
  const conversation = $("conversation");
  conversation.replaceChildren();
  for (const entry of item.conversation || []) addBubble(conversation, entry.role === "user" ? "user" : "assistant", entry.content);
  if (item.final?.message) addBubble(conversation, "assistant", item.final.message);
  $("clarificationBox").classList.toggle("hidden", item.status !== "NEEDS_INFORMATION");
  renderRequest(item.request);
  renderFindings(item.final || {}, item.findings || {});
  const traceData = await api(`/api/cases/${encodeURIComponent(item.case_id)}/trace`);
  renderTrace(traceData.events || []);
}

async function resumeCase() {
  if (!activeCaseId) return;
  const idempotencyScope = `resume:${activeCaseId}`;
  const idempotencyKey = await idempotencyKeyFor(idempotencyScope, { case_id: activeCaseId });
  $("resumeCase").disabled = true;
  try {
    const result = await api(`/api/cases/${encodeURIComponent(activeCaseId)}/resume`, {
      method: "POST", headers: { "Idempotency-Key": idempotencyKey }, body: JSON.stringify({}),
    });
    clearIdempotencyKey(idempotencyScope);
    await renderCase(result);
    await refreshCases();
    $("caseSelect").value = activeCaseId;
  } catch (error) { toast(error.message); }
  finally { $("resumeCase").disabled = false; }
}

function renderTrace(events) {
  const list = $("traceList");
  list.replaceChildren();
  $("traceCount").textContent = `${events.length} events`;
  for (const event of events) {
    const row = make("div", "trace-event");
    row.append(make("span", "sequence", String(event.sequence).padStart(2, "0")));
    row.append(make("span", "time", new Date(event.created_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" })));
    const detail = make("div", "");
    detail.append(make("strong", "", event.summary));
    const metadata = [];
    if (event.duration_ms !== null && event.duration_ms !== undefined) metadata.push(`${event.duration_ms} ms`);
    if (event.details?.attempts) metadata.push(`${event.details.attempts} attempt${event.details.attempts === 1 ? "" : "s"}`);
    if (event.details?.outcome) metadata.push(event.details.outcome);
    if (event.details?.operation_id) metadata.push(`operation ${event.details.operation_id}`);
    if (metadata.length) detail.append(make("p", "trace-metadata", metadata.join(" · ")));
    const serialized = JSON.stringify(event.details || {});
    if (serialized && serialized !== "{}") detail.append(make("p", "", serialized));
    row.append(detail, make("span", `source ${event.details?.outcome === "TEMPORARY_FAILURE" || event.details?.outcome === "INVALID_RESPONSE" ? "failure" : ""}`, event.source));
    list.append(row);
  }
}

function loadScenario() {
  const scenario = scenarios.find((item) => item.id === $("scenarioSelect").value);
  if (scenario) {
    $("complaintInput").value = scenario.complaint;
    selectedExampleId = scenario.id;
  }
  $("composePanel").classList.remove("hidden");
  $("casePanel").classList.add("hidden");
}

$("startCase").addEventListener("click", startCase);
$("sendMessage").addEventListener("click", sendMessage);
$("resumeCase").addEventListener("click", resumeCase);
$("messageInput").addEventListener("keydown", (event) => { if (event.key === "Enter") sendMessage(); });
$("caseSelect").addEventListener("change", (event) => selectCase(event.target.value));
$("newCaseButton").addEventListener("click", showCompose);
$("refreshCases").addEventListener("click", () => refreshCases().catch((error) => toast(error.message)));
$("loadScenario").addEventListener("click", loadScenario);
$("chatgptSignIn").addEventListener("click", () => {
  if ($("chatgptSignIn").dataset.connected === "true") {
    api("/api/auth/chatgpt", { method: "DELETE" })
      .then(() => initialize())
      .then(() => toast("ChatGPT account disconnected."))
      .catch((error) => toast(error.message));
    return;
  }
  window.location.assign("/api/auth/chatgpt/start");
});
$("complaintInput").addEventListener("input", () => {
  if (selectedExampleId) {
    selectedExampleId = null;
    $("scenarioSelect").value = "";
  }
});
initialize();
