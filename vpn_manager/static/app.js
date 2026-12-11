"use strict";

const $ = (id) => document.getElementById(id);
let csrf = "";
let sessionRequest = null;
let busy = false;
let currentStatus = {};
let activeJob = null;
let logBaseline = "";
let configuredFortiosUrl = "";
let pendingProposals = null;

function notice(message, kind = "") {
  $("notice").textContent = message;
  $("notice").className = `notice ${kind}`;
  $("notice").hidden = !message;
}

async function openLocalSession() {
  let response = await fetch("/api/session", {credentials: "same-origin", cache: "no-store"});
  if (response.status === 401) {
    response = await fetch("/api/session", {
      method: "POST", credentials: "same-origin",
      headers: {"Content-Type": "application/json"}, body: "{}",
    });
  }
  if (!response.ok) throw new Error("Não foi possível abrir o painel local.");
  csrf = (await response.json()).csrf_token;
}

async function ensureSession() {
  if (csrf) return;
  if (!sessionRequest) sessionRequest = openLocalSession().finally(() => { sessionRequest = null; });
  await sessionRequest;
}

async function api(path, options = {}, canRetry = true) {
  await ensureSession();
  const requestToken = csrf;
  const method = options.method || "GET";
  const headers = { ...options.headers };
  if (options.body !== undefined) headers["Content-Type"] = "application/json";
  if (!["GET", "HEAD"].includes(method) && csrf) headers["X-CSRF-Token"] = csrf;
  const response = await fetch(`/api${path}`, { credentials: "same-origin", ...options, headers });
  if (!response.ok) {
    let message = `A operação falhou (${response.status}).`;
    try {
      const body = await response.json();
      if (typeof body.detail === "string") message = body.detail;
      else if (typeof body.error === "string") message = body.error;
      else if (Array.isArray(body.detail)) message = "Confira os campos informados e tente novamente.";
    } catch (_) { /* Preserve the safe, generic message. */ }
    if (response.status === 401 && canRetry) {
      if (csrf === requestToken) {
        csrf = "";
        hideProxyCredentials();
      }
      await ensureSession();
      if (method === "GET" || method === "HEAD") return api(path, options, false);
      throw new Error("Sessão local renovada. Repita a operação.");
    }
    throw new Error(message);
  }
  return response;
}

async function apiJSON(path, options = {}) {
  return (await api(path, options)).json();
}

function fillConfig(config) {
  $("gateway").value = config.gateway || "";
  $("user").value = config.user || "";
  $("password").value = "";
  $("psk").value = "";
  $("password-state").textContent = config.password_saved ? "Senha disponível. Deixe vazio para mantê-la." : "Informe sua senha.";
  $("psk-state").textContent = config.psk_saved ? "Chave disponível. Deixe vazio para mantê-la." : "Informe a chave da rede.";
  $("save-credentials").checked = config.save_credentials !== false;
  $("crypto-profile").value = config.crypto_profile || "auto";
  $("ike-proposals").value = config.ike_proposals || "";
  $("esp-proposals").value = config.esp_proposals || "";
  $("auth-method").value = config.auth_method || "eap-mschapv2";
  $("virtual-ip").value = config.virtual_ip || "0.0.0.0";
  $("dns-servers").value = Array.isArray(config.dns_servers) ? config.dns_servers.join(", ") : (config.dns_servers || "");
  $("fortios-url").value = config.fortios_url || "";
  $("http-verify-tls").checked = config.http_verify_tls !== false;
  configuredFortiosUrl = config.fortios_url || "";
  setBusy(busy);
}

async function loadConfig() {
  fillConfig(await apiJSON("/config"));
}

function settings() {
  const config = {
    gateway: $("gateway").value.trim(),
    user: $("user").value.trim(),
    save_credentials: $("save-credentials").checked,
    crypto_profile: $("crypto-profile").value,
    ike_proposals: $("ike-proposals").value.trim(),
    esp_proposals: $("esp-proposals").value.trim(),
    auth_method: $("auth-method").value,
    virtual_ip: $("virtual-ip").value.trim() || "0.0.0.0",
    dns_servers: $("dns-servers").value.split(/[\s,]+/).map((s) => s.trim()).filter(Boolean),
    fortios_url: $("fortios-url").value.trim(),
    http_verify_tls: $("http-verify-tls").checked,
  };
  for (const name of ["password", "psk"]) if ($(name).value) config[name] = $(name).value;
  return config;
}

function setBusy(value) {
  busy = value;
  const connected = !!currentStatus.connected;
  const networkActive = connected || !!currentStatus.ike_established || currentStatus.state === "connecting";
  for (const id of ["save", "clear", "probe", "import-button", "apply-probe"]) $(id).disabled = busy || networkActive;
  for (const control of document.querySelectorAll("#config-form input, #config-form select")) control.disabled = busy || networkActive;
  $("connect").disabled = busy || networkActive;
  $("disconnect").disabled = busy || !(networkActive || currentStatus.state === "error");
  $("http-test").disabled = busy || !connected || !configuredFortiosUrl;
  $("download-wireguard").disabled = busy || !connected || !currentStatus.wireguard?.profile_ready;
}

function renderComputerAccess(status) {
  const wg = status.wireguard;
  const ready = !!(wg?.profile_ready && status.connected);
  const date = wg?.last_handshake ? new Date(wg.last_handshake * 1000) : null;
  const recent = ready && wg.active && date;
  let title = "Indisponível";
  let detail = "Não foi possível consultar o WireGuard local.";
  if (wg?.enabled === false) {
    detail = "O modo para o computador inteiro está desativado nesta instalação.";
  } else if (wg?.enabled && !ready) {
    detail = "Conecte o FortiGate para disponibilizar o perfil WireGuard.";
  } else if (ready) {
    title = recent ? "Contato recente" : "Aguardando o computador";
    detail = date
      ? `Último contato do WireGuard com o container: ${date.toLocaleString("pt-BR")}.`
      : "Importe e ative o perfil no WireGuard deste computador.";
  }
  $("computer-state").textContent = title;
  $("computer-detail").textContent = detail;
  $("computer-dot").className = `dot${recent ? " connected" : ""}`;
  $("download-wireguard").disabled = busy || !ready;
}

function renderBrowserAccess(status) {
  const access = status.browser_access || {};
  const ready = !!access.ready && !!status.connected;
  $("browser-state").textContent = ready ? "Proxy disponível" : "Proxy indisponível";
  $("browser-dot").className = `dot ${ready ? "connected" : ""}`;
  $("browser-detail").textContent = ready
    ? "Abra o lançador e digite o IP ou nome do serviço na janela do navegador VPN."
    : "Conecte o túnel FortiGate para navegar pelo proxy.";
  $("browser-address").textContent = access.host && access.port ? `${access.host}:${access.port}` : "";
}

function hideProxyCredentials() {
  $("proxy-username").value = "";
  $("proxy-password").value = "";
  $("proxy-credentials").hidden = true;
  $("toggle-proxy-credentials").setAttribute("aria-expanded", "false");
  $("toggle-proxy-credentials").textContent = "Mostrar credenciais do proxy";
}

function renderStatus(status) {
  currentStatus = status;
  const labels = {disconnected: "Desconectado", connecting: "Conectando…", connected: "Conectado", disconnecting: "Desconectando…", probing: "Sondando IKE…", error: "Falha na conexão"};
  const state = status.state || (status.connected ? "connected" : "disconnected");
  $("vpn-state").textContent = labels[state] || "Verificando…";
  $("vpn-dot").className = `dot ${status.connected ? "connected" : ["connecting", "disconnecting", "probing"].includes(state) ? "busy" : state === "error" ? "error" : ""}`;
  $("vpn-detail").textContent = status.error || (status.connected ? "Túnel IPsec estabelecido e encaminhamento disponível." : "Conecte ao FortiGate para disponibilizar a rede VPN.");
  $("assigned-vip").textContent = status.vip || "—";
  $("assigned-dns").textContent = Array.isArray(status.dns_servers) && status.dns_servers.length ? status.dns_servers.join(", ") : "—";
  renderComputerAccess(status);
  renderBrowserAccess(status);
  if (!activeJob) setBusy(!!status.busy || ["disconnecting", "probing"].includes(state));
}

function showProbeResult(result) {
  if (!result || typeof result.ike_proposals !== "string" || typeof result.esp_proposals !== "string") return;
  pendingProposals = result;
  $("probe-result-name").textContent = result.name || "Negociação IKE confirmada pelo gateway.";
  $("probe-result-ike").textContent = result.ike_proposals;
  $("probe-result-esp").textContent = result.esp_proposals;
  $("probe-result").hidden = false;
}

function renderLogs(payload) {
  const entries = Array.isArray(payload) ? payload : (payload.lines || payload.logs || []);
  let text = typeof entries === "string" ? entries : entries.map((item) => typeof item === "string" ? item : item.message || JSON.stringify(item)).join("\n");
  if (logBaseline && text.startsWith(logBaseline)) text = text.slice(logBaseline.length).trimStart();
  $("logs").textContent = text || "Nenhuma atividade nova.";
}

async function refresh() {
  try {
    const status = await apiJSON("/status");
    renderStatus(status);
    renderLogs(await apiJSON("/logs"));
  } catch (error) {
    if (csrf) {
      $("vpn-state").textContent = "Serviço indisponível";
      $("vpn-dot").className = "dot error";
      $("vpn-detail").textContent = error.message;
      renderComputerAccess({});
      renderBrowserAccess({});
    }
  }
}

async function pollJob() {
  if (!activeJob || !csrf) return;
  try {
    const job = await apiJSON(`/jobs/${encodeURIComponent(activeJob)}`);
    const progress = Math.max(0, Math.min(100, Number(job.progress || 0)));
    $("job-message").textContent = job.message || "Operação em andamento…";
    $("job-progress").value = progress;
    $("job-percent").textContent = `${progress}%`;
    if (["succeeded", "failed"].includes(job.state)) {
      activeJob = null;
      setBusy(false);
      if (job.state === "failed") notice(job.error || job.message || "A operação falhou.", "error");
      else if (job.operation === "http-test" && job.result) notice(`O endereço salvo respondeu com HTTP ${job.result.status_code}.`, "success");
      else if (job.operation === "disconnect") notice("FortiGate desconectado. Reconecte para voltar a navegar pelo perfil VPN.", "success");
      else notice(job.message || "Operação concluída.", "success");
      if (["connect", "probe"].includes(job.operation)) await loadConfig();
      if (job.operation === "probe" && job.state === "succeeded") showProbeResult(job.result);
      await refresh();
      return;
    }
    window.setTimeout(pollJob, 900);
  } catch (error) {
    activeJob = null;
    setBusy(false);
    notice(error.message, "error");
  }
}

async function runAction(operation) {
  if (busy) return;
  if (["connect", "probe"].includes(operation) && !$("config-form").reportValidity()) return;
  setBusy(true);
  notice("");
  $("job-view").hidden = false;
  $("job-message").textContent = "Iniciando operação…";
  $("job-progress").value = 0;
  $("job-percent").textContent = "0%";
  if (operation === "probe") {
    pendingProposals = null;
    $("probe-result").hidden = true;
  }
  try {
    const job = await apiJSON(`/actions/${operation}`, {method: "POST", body: JSON.stringify(["connect", "probe"].includes(operation) ? settings() : {})});
    activeJob = job.id;
    if (!activeJob) throw new Error("O serviço não retornou a identificação da operação.");
    $("password").value = "";
    $("psk").value = "";
    await pollJob();
  } catch (error) {
    activeJob = null;
    setBusy(false);
    notice(error.message, "error");
  }
}

async function download(path, filename, successMessage) {
  const sessionToken = csrf;
  try {
    const response = await api(path, {cache: "no-store"});
    const blob = await response.blob();
    if (!csrf || csrf !== sessionToken) return;
    const url = URL.createObjectURL(blob);
    const link = document.createElement("a");
    link.href = url;
    link.download = filename;
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 30000);
    notice(successMessage, "success");
  } catch (error) { notice(error.message, "error"); }
}

$("config-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (busy) return;
  setBusy(true);
  try {
    const result = await apiJSON("/config", {method: "PUT", body: JSON.stringify(settings())});
    if (result.gateway !== undefined) fillConfig(result); else await loadConfig();
    pendingProposals = null;
    $("probe-result").hidden = true;
    notice("Configuração salva.", "success");
  } catch (error) { notice(error.message, "error"); }
  finally { setBusy(false); }
});
$("clear").addEventListener("click", async () => {
  if (!window.confirm("Apagar a configuração e as credenciais salvas? Desconecte a VPN antes de continuar.")) return;
  try {
    await api("/config", {method: "DELETE"});
    await loadConfig();
    notice("Configuração apagada.", "success");
  } catch (error) { notice(error.message, "error"); }
});
$("show-secrets").addEventListener("change", () => {
  for (const name of ["password", "psk"]) $(name).type = $("show-secrets").checked ? "text" : "password";
});
$("crypto-profile").addEventListener("change", () => {
  $("ike-proposals").value = "";
  $("esp-proposals").value = "";
});
$("apply-probe").addEventListener("click", () => {
  if (!pendingProposals || busy) return;
  $("ike-proposals").value = pendingProposals.ike_proposals;
  $("esp-proposals").value = pendingProposals.esp_proposals;
  document.querySelector(".advanced").open = true;
  notice("Propostas aplicadas ao formulário. Salve a configuração para confirmá-las.");
  $("ike-proposals").focus();
});
$("connect").addEventListener("click", () => runAction("connect"));
$("disconnect").addEventListener("click", () => runAction("disconnect"));
$("probe").addEventListener("click", () => runAction("probe"));
$("http-test").addEventListener("click", () => runAction("http-test"));
$("download-wireguard").addEventListener("click", () => download("/wireguard/profile", "fortivpn.conf", "Perfil baixado. Importe e ative fortivpn.conf no WireGuard deste computador."));
$("download-launchers").addEventListener("click", () => download("/browser-access/launchers", "navegador-vpn.zip", "Lançadores baixados. Extraia o ZIP e abra o arquivo do seu sistema."));
$("browser-setup").addEventListener("toggle", () => {
  if (!$("browser-setup").open) hideProxyCredentials();
});
$("toggle-proxy-credentials").addEventListener("click", async () => {
  if (!$("proxy-credentials").hidden) {
    hideProxyCredentials();
    return;
  }
  const button = $("toggle-proxy-credentials");
  const sessionToken = csrf;
  button.disabled = true;
  try {
    const credentials = await apiJSON("/browser-access/credentials", {cache: "no-store"});
    if (!csrf || csrf !== sessionToken || !$("browser-setup").open) return;
    $("proxy-username").value = credentials.username;
    $("proxy-password").value = credentials.password;
    $("proxy-credentials").hidden = false;
    button.setAttribute("aria-expanded", "true");
    button.textContent = "Ocultar credenciais do proxy";
  } catch (error) { notice(error.message, "error"); }
  finally { button.disabled = false; }
});
window.addEventListener("pagehide", hideProxyCredentials);
$("diagnostics").addEventListener("click", () => download("/diagnostics", "diagnostico-vpn.zip", "Diagnóstico baixado."));
$("clear-logs").addEventListener("click", async () => {
  try {
    const payload = await apiJSON("/logs");
    const entries = Array.isArray(payload) ? payload : (payload.lines || payload.logs || []);
    logBaseline = typeof entries === "string" ? entries : entries.map((item) => typeof item === "string" ? item : item.message || JSON.stringify(item)).join("\n");
    $("logs").textContent = "Visualização limpa. Os registros continuam disponíveis no diagnóstico.";
  } catch (error) { notice(error.message, "error"); }
});
$("import-button").addEventListener("click", () => $("import-file").click());
$("import-file").addEventListener("change", async () => {
  const file = $("import-file").files[0];
  if (!file) return;
  try {
    if (file.size > 60000) throw new Error("O arquivo de configuração deve ter até 60 KB.");
    const text = await file.text();
    let payload;
    if (text.trimStart().startsWith("{")) {
      let parsed;
      try { parsed = JSON.parse(text); }
      catch (_) { throw new Error("O arquivo JSON é inválido."); }
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) throw new Error("O arquivo deve conter um objeto JSON.");
      payload = {format: "json", content: text};
    } else payload = {format: "env", content: text};
    await apiJSON("/config/import", {method: "POST", body: JSON.stringify(payload)});
    await loadConfig();
    notice("Configuração importada. Confira os dados antes de conectar.", "success");
  } catch (error) { notice(error.message, "error"); }
  finally { $("import-file").value = ""; }
});

async function start() {
  try {
    await loadConfig();
    $("dashboard").inert = false;
    notice("");
  } catch (error) {
    notice(error.message, "error");
    window.setTimeout(start, 4000);
    return;
  }
  await refresh();
  window.setInterval(refresh, 4000);
}
start();
