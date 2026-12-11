"use client";

import { FormEvent, useState } from "react";

const API_URL = (
  process.env.NEXT_PUBLIC_API_URL || "https://api.ainulon.com"
).replace(/\/$/, "");

type Instructions = {
  meta_tag: string;
  meta_where: string;
  file_url: string;
  file_content: string;
};

type Site = {
  domain: string;
  status: string;
  verified: boolean;
  verified_at?: string | null;
  sitemap_url?: string | null;
  indexed_pages?: number;
  token?: string;
  instructions?: Instructions;
  method?: string | null;
  message?: string;
};

async function call(path: string, body?: object): Promise<Site> {
  const response = await fetch(`${API_URL}${path}`, {
    method: body ? "POST" : "GET",
    headers: body ? { "Content-Type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
    referrerPolicy: "no-referrer",
  });

  const data = await response.json().catch(() => null);

  if (!response.ok) {
    const detail = data?.detail;
    throw new Error(
      typeof detail === "string"
        ? detail
        : "Não foi possível falar com o Ainulon agora. Tente de novo."
    );
  }

  return data as Site;
}

function CopyBox({ label, value }: { label: string; value: string }) {
  const [copied, setCopied] = useState(false);

  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    } catch {
      setCopied(false);
    }
  }

  return (
    <div className="mt-2">
      <p className="mb-1 text-sm text-zinc-600">{label}</p>
      <div className="flex items-stretch gap-2">
        <code className="min-w-0 flex-1 overflow-x-auto whitespace-nowrap rounded-lg bg-zinc-100 px-3 py-2.5 text-sm text-zinc-800">
          {value}
        </code>
        <button
          type="button"
          onClick={copy}
          className="shrink-0 rounded-lg border border-zinc-300 px-3 text-sm font-medium text-zinc-700 hover:bg-zinc-50"
        >
          {copied ? "Copiado" : "Copiar"}
        </button>
      </div>
    </div>
  );
}

export default function SitesPage() {
  const [domain, setDomain] = useState("");
  const [sitemap, setSitemap] = useState("");
  const [site, setSite] = useState<Site | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function register(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setNotice(null);

    try {
      const data = await call("/sites", {
        domain: domain.trim(),
        sitemap_url: sitemap.trim() || null,
      });
      setSite(data);
    } catch (caught) {
      setError((caught as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function verify() {
    if (!site) return;
    setBusy(true);
    setError(null);
    setNotice(null);

    try {
      const data = await call("/sites/verify", { domain: site.domain });
      setSite(data);

      if (!data.verified) {
        setNotice(data.message || "Ainda não encontramos o código no site.");
      }
    } catch (caught) {
      setError((caught as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const badge = site
    ? `<a href="https://ainulon.com/sites" rel="noopener" style="display:inline-block;padding:6px 12px;border:1px solid #1d4ed8;border-radius:999px;color:#1d4ed8;font:600 13px system-ui,sans-serif;text-decoration:none">Verificado pelo Ainulon</a>`
    : "";

  return (
    <main className="min-h-screen bg-white text-zinc-900">
      <div className="mx-auto max-w-2xl px-6 py-14">
        <a href="/" className="text-sm font-medium text-blue-700 hover:underline">
          ← Voltar para a busca
        </a>

        <p className="mt-8 text-sm font-semibold uppercase tracking-wider text-blue-700">
          Ainulon para Sites
        </p>
        <h1 className="mt-2 text-4xl font-semibold tracking-tight">
          Só sites verificados entram no Ainulon
        </h1>
        <p className="mt-4 text-lg leading-8 text-zinc-600">
          O índice do Ainulon é fechado: só aparecem sites cujo dono comprovou
          que é dono. Sem fazendas de conteúdo, sem spam. Cadastre o seu e
          ganhe o selo de site verificado.
        </p>

        {!site && (
          <form onSubmit={register} className="mt-10 space-y-5">
            <div>
              <label htmlFor="domain" className="block text-sm font-medium text-zinc-800">
                Domínio do site
              </label>
              <input
                id="domain"
                required
                value={domain}
                onChange={(event) => setDomain(event.target.value)}
                placeholder="seusite.com.br"
                autoCapitalize="off"
                autoComplete="off"
                spellCheck={false}
                className="mt-2 w-full rounded-xl border border-zinc-300 px-4 py-3 text-lg outline-none focus:border-blue-500"
              />
            </div>

            <div>
              <label htmlFor="sitemap" className="block text-sm font-medium text-zinc-800">
                Sitemap (opcional)
              </label>
              <input
                id="sitemap"
                value={sitemap}
                onChange={(event) => setSitemap(event.target.value)}
                placeholder="https://seusite.com.br/sitemap.xml"
                autoCapitalize="off"
                autoComplete="off"
                spellCheck={false}
                className="mt-2 w-full rounded-xl border border-zinc-300 px-4 py-3 outline-none focus:border-blue-500"
              />
              <p className="mt-2 text-sm text-zinc-500">
                Se ficar em branco, procuramos o sitemap sozinhos.
              </p>
            </div>

            <button
              type="submit"
              disabled={busy}
              className="rounded-full bg-blue-700 px-6 py-3 font-medium text-white hover:bg-blue-800 disabled:opacity-60"
            >
              {busy ? "Cadastrando..." : "Cadastrar site"}
            </button>
          </form>
        )}

        {error && <p className="mt-6 text-red-700">{error}</p>}

        {site && !site.verified && site.instructions && (
          <section className="mt-10 rounded-2xl border border-zinc-200 p-6">
            <h2 className="text-xl font-semibold">Comprove que {site.domain} é seu</h2>
            <p className="mt-2 text-zinc-600">
              Escolha um dos dois jeitos e depois toque em Verificar.
            </p>

            <h3 className="mt-6 font-semibold">Jeito 1: meta tag</h3>
            <p className="mt-1 text-sm text-zinc-600">{site.instructions.meta_where}.</p>
            <CopyBox label="Cole no código do site:" value={site.instructions.meta_tag} />

            <h3 className="mt-6 font-semibold">Jeito 2: arquivo</h3>
            <p className="mt-1 text-sm text-zinc-600">
              Crie um arquivo neste endereço com o código abaixo como único conteúdo.
            </p>
            <CopyBox label="Endereço do arquivo:" value={site.instructions.file_url} />
            <CopyBox label="Conteúdo:" value={site.instructions.file_content} />

            {notice && <p className="mt-6 text-amber-700">{notice}</p>}

            <div className="mt-6 flex flex-wrap gap-3">
              <button
                type="button"
                onClick={verify}
                disabled={busy}
                className="rounded-full bg-blue-700 px-6 py-3 font-medium text-white hover:bg-blue-800 disabled:opacity-60"
              >
                {busy ? "Verificando..." : "Verificar"}
              </button>
              <button
                type="button"
                onClick={() => {
                  setSite(null);
                  setNotice(null);
                }}
                className="rounded-full border border-zinc-300 px-6 py-3 font-medium text-zinc-700 hover:bg-zinc-50"
              >
                Outro site
              </button>
            </div>
            <p className="mt-4 text-sm text-zinc-500">
              Pode fechar esta página e voltar depois: cadastre o mesmo domínio
              de novo e o código continua o mesmo.
            </p>
          </section>
        )}

        {site && site.verified && (
          <section className="mt-10 rounded-2xl border border-green-200 bg-green-50 p-6">
            <h2 className="text-xl font-semibold text-green-900">
              {site.domain} está verificado
            </h2>
            <p className="mt-2 text-green-900">
              O crawler do Ainulon vai ler o sitemap e indexar as páginas nas
              próximas horas. Os subdomínios (www, blog...) também estão incluídos.
            </p>
            {typeof site.indexed_pages === "number" && (
              <p className="mt-2 text-sm text-green-800">
                Páginas indexadas até agora: {site.indexed_pages.toLocaleString("pt-BR")}
              </p>
            )}

            <h3 className="mt-6 font-semibold text-zinc-900">Selo para o seu site</h3>
            <div className="mt-3">
              <a
                href="https://ainulon.com/sites"
                className="inline-block rounded-full border border-blue-700 px-3 py-1.5 text-sm font-semibold text-blue-700 no-underline"
              >
                Verificado pelo Ainulon
              </a>
            </div>
            <CopyBox label="Código do selo:" value={badge} />
          </section>
        )}

        <section className="mt-14 space-y-4 text-zinc-700">
          <h2 className="text-lg font-semibold text-zinc-900">Por que verificar</h2>
          <p className="leading-7">
            No Ainulon, cada resultado vem de um site com dono identificado.
            Quem busca encontra menos spam; quem tem site aparece num lugar onde
            não precisa disputar com fazendas de conteúdo.
          </p>
          <p className="leading-7">
            A verificação não coleta dados de quem visita o seu site. O Ainulon
            só lê a página inicial ou o arquivo para conferir o código.
          </p>
        </section>
      </div>
    </main>
  );
}
