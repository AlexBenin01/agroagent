// Pannello previsione: probabilità di pioggia per domani e verifica in partita.
//
// Mostra il conteggio azzeccate/sbagliate perché è ciò che si capisce a colpo
// d'occhio, ma sempre accanto al Brier Skill Score: su eventi sbilanciati come
// la pioggia il solo conteggio inganna ("non piove mai" ci prende ~70% delle
// volte). E il numero di campioni resta sempre visibile, perché con poche
// previsioni verificate il BSS è ancora rumore.
import { MCP_BASE } from "./config.js";

let fieldId = null;

export function initForecast(fid) {
  fieldId = fid;
  refreshForecast();
}

export async function refreshForecast() {
  if (!fieldId) return;
  const body = document.getElementById("forecast-body");
  if (!body) return;
  try {
    const resp = await fetch(`${MCP_BASE}/api/fields/${fieldId}/forecast`);
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    body.innerHTML = renderForecast(data.forecast) + renderSkill(data.skill);
  } catch (err) {
    body.innerHTML = `<span class="muted">Previsione non disponibile: ${err.message}</span>`;
  }
}

function pct(v) {
  return `${Math.round(v * 100)}%`;
}

function renderForecast(f) {
  if (!f) return "";
  const p = f.rain_probability;
  const clim = f.climatology_prob;
  // il colore segue la soglia operativa dell'agente (0.30), non un gusto
  const level = p >= 0.6 ? "high" : p >= 0.3 ? "mid" : "low";
  const verdict = p >= 0.3
    ? "trattamento sconsigliato: il prodotto verrebbe dilavato"
    : "finestra utile per trattare";
  const vsClim = p > clim ? "sopra" : p < clim ? "sotto" : "in linea con";

  return `
    <div class="fc-headline">
      <span class="fc-prob ${level}">${pct(p)}</span>
      <span class="fc-label">di pioggia il ${f.target_date}<br>
        <span class="muted">≥ ${f.threshold_mm} mm · orizzonte 1 giorno</span></span>
    </div>
    <div class="fc-bar"><span class="fc-fill ${level}" style="width:${p * 100}%"></span>
      <span class="fc-clim" style="left:${clim * 100}%" title="climatologia del mese: ${pct(clim)}"></span>
    </div>
    <p class="fc-verdict">${verdict}</p>
    <p class="muted fc-note">${pct(clim)} è la norma del mese: siamo ${vsClim} la climatologia.</p>
  `;
}

function renderSkill(s) {
  if (!s || !s.verified) {
    return `<h3>Affidabilità</h3><p class="muted">${
      s?.note || "nessuna previsione ancora verificata"
    }</p>`;
  }
  const bss = s.brier_skill_score;
  const bssClass = bss > 0 ? "good" : "bad";
  const bssText = bss > 0
    ? "meglio della climatologia"
    : "non meglio della climatologia";

  let html = `<h3>Affidabilità <span class="muted">(n=${s.verified})</span></h3>
    <ul class="fc-stats">
      <li><span>azzeccate</span><b class="good">${s.azzeccate}</b></li>
      <li><span>sbagliate</span><b class="bad">${s.sbagliate}</b></li>
      <li><span>Brier score</span><b>${s.brier_score}</b></li>
      <li title="positivo = il modello batte la climatologia">
        <span>Brier Skill Score</span><b class="${bssClass}">${bss > 0 ? "+" : ""}${bss}</b></li>
    </ul>
    <p class="muted fc-note">BSS ${bss > 0 ? "+" : ""}${bss}: ${bssText}.
      Il conteggio azzeccate da solo direbbe ${pct(s.hit_rate)}, ma "non piove mai"
      ne prenderebbe già ${pct(1 - s.freq_osservata)}.</p>`;

  if (s.sample_warning) {
    html += `<p class="fc-warning">⚠ ${s.sample_warning}</p>`;
  }

  if (s.reliability?.length) {
    html += `<h3>Curva di affidabilità</h3>
      <table class="fc-reliability">
        <tr><th>previsto</th><th>osservato</th><th>n</th></tr>`;
    for (const b of s.reliability) {
      // scarto fra promesso e mantenuto: verde se il modello è onesto
      const gap = Math.abs(b.predicted - b.observed);
      const cls = gap <= 0.1 ? "good" : gap <= 0.2 ? "" : "bad";
      html += `<tr><td>${pct(b.predicted)}</td>
        <td class="${cls}">${pct(b.observed)}</td><td class="muted">${b.n}</td></tr>`;
    }
    html += "</table>";
  }
  return html;
}
