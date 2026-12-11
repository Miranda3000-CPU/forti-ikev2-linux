"use strict";

(() => {
  const byId = (id) => document.getElementById(id);
  const tour = byId("tour");
  const card = byId("tour-card");
  const ring = byId("tour-ring");
  const steps = [
    ["#gateway", "Configure o FortiGate", "Informe o gateway, o usuário, a senha e a chave compartilhada fornecidos pela sua organização."],
    ["#connect", "Conecte o container", "Use Conectar FortiGate. Depois, confira o estado do túnel no painel."],
    ["#computer-setup summary", "Use a VPN no computador inteiro", "Com o FortiGate conectado, abra Configurar computador e baixe fortivpn.conf. Importe o arquivo no WireGuard do Windows ou macOS ou no gerenciador de rede do Linux. Se fortivpn já estiver listado, basta ativá-lo."],
    ["#computer-state", "Abra o endereço original", "Com fortivpn ativo, abra o IP ou nome do serviço, incluindo a porta. O contato recente indica que o computador se comunicou com o container. Para voltar à internet comum, desligue fortivpn no computador."],
    ["#browser-setup summary", "Use só o navegador, se preferir", "Com o perfil do computador desligado, esta opção permite acessar os dashboards em uma janela dedicada do Chrome ou Chromium. Baixe o lançador e siga as instruções do painel."]
  ];
  let step = 0;
  let target;
  let previousScroll;

  function place() {
    if (!tour.open || !target) return;
    const r = target.getBoundingClientRect();
    const w = tour.clientWidth, h = tour.clientHeight;
    Object.assign(ring.style, {top: r.top - 4 + "px", left: r.left - 4 + "px", width: r.width + 8 + "px", height: r.height + 8 + "px"});
    const ch = card.offsetHeight;
    const top = h - r.bottom >= ch + 20 || r.top < ch + 20 ? r.bottom + 12 : r.top - ch - 12;
    card.style.top = Math.max(12, Math.min(h - ch - 12, top)) + "px";
    card.style.left = Math.max(12, Math.min(w - card.offsetWidth - 12, r.left)) + "px";
  }
  function show(index) {
    step = index;
    const [selector, title, text] = steps[index];
    target = document.querySelector(selector);
    byId("tour-title").textContent = title;
    byId("tour-text").textContent = text;
    byId("tour-count").textContent = "Etapa " + (index + 1) + " de " + steps.length;
    byId("tour-back").disabled = index === 0;
    byId("tour-next").textContent = index === steps.length - 1 ? "Concluir" : "Próximo";
    target.scrollIntoView({block: "center", behavior: "instant"});
    // On a short display reserve room below the target for the instructions.
    if (tour.clientHeight < card.offsetHeight * 2 + target.offsetHeight + 40) {
      window.scrollBy({top: target.getBoundingClientRect().top - 12, behavior: "instant"});
    }
    place();
  }
  byId("tour-open").addEventListener("click", () => {
    previousScroll = window.scrollY;
    tour.showModal();
    show(0);
    byId("tour-next").focus();
  });
  byId("tour-next").addEventListener("click", () => step < steps.length - 1 ? show(step + 1) : tour.close());
  byId("tour-back").addEventListener("click", () => { if (step) show(step - 1); });
  byId("tour-close").addEventListener("click", () => tour.close());
  tour.addEventListener("keydown", (event) => {
    if (event.key === "ArrowRight" && step < steps.length - 1) { event.preventDefault(); show(step + 1); }
    if (event.key === "ArrowLeft" && step) { event.preventDefault(); show(step - 1); }
  });
  tour.addEventListener("close", () => {
    byId("tour-open").focus({preventScroll:true});
    window.scrollTo({top: previousScroll, behavior: "instant"});
  });
  window.addEventListener("resize", place);
  window.addEventListener("scroll", place, {passive:true});
  new ResizeObserver(place).observe(card);
})();
