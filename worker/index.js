// Worker "allerta-meteo-cron": ogni 30 minuti avvia il workflow GitHub che
// aggiorna alert.json. Gli orari pianificati di GitHub Actions vengono spesso
// ritardati di ore; il timer di Cloudflare invece è puntuale.
//
// Segreto richiesto: GITHUB_TOKEN (fine-grained token, solo questo repository,
// permesso "Actions: Read and write").
//
// Ogni problema fa risultare FALLITA l'esecuzione nei log del Worker
// (Workers & Pages > allerta-meteo-cron > Logs), così si nota:
// - segreto GITHUB_TOKEN mancante;
// - GitHub che rifiuta l'avvio del workflow;
// - alert.json pubblicato più vecchio di MAX_DATA_AGE_MS (il workflow parte
//   ma non riesce ad aggiornare i dati).

const REPO = 'francescofidanza-kekkentre/allerta_meteo_aversa';
const WORKFLOW = 'update-alert.yml';
const ALERT_URL = `https://raw.githubusercontent.com/${REPO}/main/alert.json`;
// Stessa soglia dell'avviso "dati non aggiornati" nell'app.
const MAX_DATA_AGE_MS = 2 * 60 * 60 * 1000;

async function startWorkflow(env) {
  if (!env.GITHUB_TOKEN) {
    throw new Error('GITHUB_TOKEN mancante: impostalo nei segreti del Worker (npx wrangler secret put GITHUB_TOKEN).');
  }
  const res = await fetch(
    `https://api.github.com/repos/${REPO}/actions/workflows/${WORKFLOW}/dispatches`,
    {
      method: 'POST',
      headers: {
        Authorization: `Bearer ${env.GITHUB_TOKEN}`,
        Accept: 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
        'User-Agent': 'allerta-meteo-cron',
      },
      body: JSON.stringify({ ref: 'main' }),
    },
  );
  if (res.status !== 204) {
    throw new Error(`GitHub ha risposto ${res.status} all'avvio del workflow: ${await res.text()}`);
  }
}

// Età dei dati pubblicati: il fatto che GitHub accetti l'avvio del workflow
// non garantisce che alert.json venga davvero aggiornato.
async function checkDataAge() {
  const res = await fetch(ALERT_URL, { cf: { cacheTtl: 0 } });
  if (!res.ok) throw new Error(`alert.json non leggibile da GitHub: HTTP ${res.status}`);
  const data = await res.json();
  const updated = Date.parse(data.updated_at_iso || '');
  if (!Number.isFinite(updated)) throw new Error('alert.json senza updated_at_iso valido.');
  const ageMinutes = Math.round((Date.now() - updated) / 60000);
  if (Date.now() - updated > MAX_DATA_AGE_MS) {
    throw new Error(`alert.json non aggiornato da ${ageMinutes} minuti: controlla il workflow ${WORKFLOW} su GitHub.`);
  }
  return ageMinutes;
}

export default {
  async scheduled(controller, env, ctx) {
    const errors = [];
    try {
      await startWorkflow(env);
      console.log(`Workflow ${WORKFLOW} avviato (${controller.cron}).`);
    } catch (err) {
      errors.push(err.message);
    }
    try {
      console.log(`alert.json aggiornato ${await checkDataAge()} minuti fa.`);
    } catch (err) {
      errors.push(err.message);
    }
    if (errors.length) {
      // Un errore qui fa risultare fallita l'esecuzione nei log del Worker.
      throw new Error(errors.join(' | '));
    }
  },
};
