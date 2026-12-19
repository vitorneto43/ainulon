"use client";

import { FormEvent, useCallback, useEffect, useState } from "react";

const API_URL = (
  process.env.NEXT_PUBLIC_API_URL || "https://api.ainulon.com"
).replace(/\/$/, "");

// O login fica só neste navegador (localStorage), sem cookies.
const TOKEN_KEY = "ainulon_ads_token";

type Ad = {
  id: number;
  title: string;
  url: string;
  description: string;
  keywords: string[];
  active: boolean;
  impressions: number;
  clicks: number;
};

type Account = {
  email: string;
  name: string;
  plan_status: string;
  active: boolean;
  slots: number;
  price: string;
  ads: Ad[];
};

type AdForm = { id?: number; title: string; url: string; description: string; keywords: string; active: boolean };

const EMPTY_FORM: AdForm = { title: "", url: "", description: "", keywords: "", active: true };

async function api<T>(path: string, token: string | null, method = "GET", body?: object): Promise<T> {
  const headers: Record<string, string> = {};
  if (body) headers["Content-Type"] = "application/json";
  if (token) headers["Authorization"] = `Bearer ${token}`;
  let response: Response;
  try {
    response = await fetch(`${API_URL}${path}`, {
      method,
      headers,
      body: body ? JSON.stringify(body) : undefined,
      referrerPolicy: "no-referrer",
    });
  } catch {
    throw new Error("Sem conexão com o servidor. Tente de novo em instantes.");
  }
  const data = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = data?.detail;
    throw new Error(
      typeof detail === "string" ? detail : Array.isArray(detail) ? "Confira os campos." : "Algo deu errado."
    );
  }
  return data as T;
}

const input =
  "w-full rounded-xl border border-zinc-300 px-4 py-3 outline-none focus:border-blue-500";
const primary =
  "rounded-full bg-blue-600 px-6 py-3 font-medium text-white hover:bg-blue-700 disabled:opacity-60";
const secondary =
  "rounded-full border border-zinc-300 px-5 py-2.5 text-sm font-medium text-zinc-700 hover:bg-zinc-50";

export default function Anunciar() {
  const [token, setToken] = useState<string | null>(null);
  const [account, setAccount] = useState<Account | null>(null);
  const [mode, setMode] = useState<"login" | "signup">("signup");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [form, setForm] = useState<AdForm | null>(null);
  const [quantity, setQuantity] = useState(1);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [ready, setReady] = useState(false);

  const logout = useCallback(() => {
    localStorage.removeItem(TOKEN_KEY);
    setToken(null);
    setAccount(null);
  }, []);

  const load = useCallback(
    async (t: string) => {
      try {
        setAccount(await api<Account>("/me", t));
      } catch {
        logout();
      }
    },
    [logout]
  );

  useEffect(() => {
    const t = localStorage.getItem(TOKEN_KEY);
    if (t) {
      setToken(t);
      load(t).finally(() => setReady(true));
    } else setReady(true);
    if (new URLSearchParams(window.location.search).get("pago")) {
      setNotice("Pagamento recebido! Seus anúncios entram no ar em instantes.");
    }
  }, [load]);

  async function auth(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const data = await api<{ token: string; account: Account }>(
        mode === "signup" ? "/auth/signup" : "/auth/login",
        null,
        "POST",
        mode === "signup" ? { email, password, name } : { email, password }
      );
      localStorage.setItem(TOKEN_KEY, data.token);
      setToken(data.token);
      setAccount(data.account);
      setPassword("");
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function saveAd(event: FormEvent) {
    event.preventDefault();
    if (!form) return;
    setBusy(true);
    setError("");
    try {
      const body = { ...form, keywords: form.keywords };
      const data = form.id
        ? await api<Account>(`/ads/${form.id}`, token, "PUT", body)
        : await api<Account>("/ads", token, "POST", body);
      setAccount(data);
      setForm(null);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function removeAd(id: number) {
    if (!confirm("Apagar este anúncio?")) return;
    try {
      setAccount(await api<Account>(`/ads/${id}`, token, "DELETE"));
    } catch (err) {
      setError((err as Error).message);
    }
  }

  async function pay(path: "/billing/checkout" | "/billing/portal") {
    setBusy(true);
    setError("");
    try {
      const data = await api<{ url: string }>(path, token, "POST", path === "/billing/checkout" ? { quantity } : {});
      window.location.href = data.url;
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  }

  return (
    <main className="min-h-screen bg-white text-zinc-900">
      <div className="mx-auto max-w-3xl px-5 py-8">
        <div className="mb-8 flex items-center justify-between">
          <a href="/">
            <img src="/ainulon-logo.png" alt="Ainulon" className="h-auto w-36" />
          </a>
          {account && (
            <button type="button" onClick={logout} className="text-sm text-blue-700 hover:underline">
              Sair
            </button>
          )}
        </div>

        <h1 className="text-3xl font-semibold">Anuncie no Ainulon</h1>
        <p className="mt-3 leading-7 text-zinc-600">
          Seu anúncio aparece no topo dos resultados, com o selo <strong>Patrocinado</strong>, quando alguém
          busca as palavras que você escolher. Sem rastrear ninguém: o anúncio é mostrado pelas palavras da busca,
          não pelo perfil da pessoa.
        </p>

        {notice && <p className="mt-6 rounded-xl bg-green-50 p-4 text-green-800">{notice}</p>}
        {error && <p className="mt-6 rounded-xl bg-red-50 p-4 text-red-800">{error}</p>}

        {!ready ? (
          <p className="mt-8 text-zinc-500">Carregando...</p>
        ) : !account ? (
          <section className="mt-8 rounded-2xl border border-zinc-200 p-6">
            <div className="mb-5 flex gap-2">
              <button
                type="button"
                onClick={() => setMode("signup")}
                className={`rounded-full px-4 py-2 text-sm font-medium ${mode === "signup" ? "bg-blue-600 text-white" : "text-zinc-700 hover:bg-zinc-50"}`}
              >
                Criar conta
              </button>
              <button
                type="button"
                onClick={() => setMode("login")}
                className={`rounded-full px-4 py-2 text-sm font-medium ${mode === "login" ? "bg-blue-600 text-white" : "text-zinc-700 hover:bg-zinc-50"}`}
              >
                Entrar
              </button>
            </div>
            <form onSubmit={auth} className="space-y-3">
              {mode === "signup" && (
                <input className={input} placeholder="Nome da empresa" value={name} onChange={(e) => setName(e.target.value)} />
              )}
              <input className={input} type="email" required placeholder="E-mail" value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="email" />
              <input
                className={input}
                type="password"
                required
                minLength={mode === "signup" ? 8 : 1}
                placeholder={mode === "signup" ? "Senha (mínimo 8 caracteres)" : "Senha"}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                autoComplete={mode === "signup" ? "new-password" : "current-password"}
              />
              <button className={primary} disabled={busy}>
                {busy ? "Aguarde..." : mode === "signup" ? "Criar conta" : "Entrar"}
              </button>
            </form>
          </section>
        ) : (
          <>
            <section className="mt-8 rounded-2xl border border-zinc-200 p-6">
              <p className="text-sm text-zinc-500">{account.name || account.email}</p>
              {account.active ? (
                <>
                  <p className="mt-1 text-lg font-medium text-green-700">
                    Assinatura ativa · {account.slots} anúncio{account.slots === 1 ? "" : "s"} no ar
                  </p>
                  <button type="button" className={`${secondary} mt-4`} onClick={() => pay("/billing/portal")} disabled={busy}>
                    Mudar quantidade, cartão ou cancelar
                  </button>
                </>
              ) : (
                <>
                  <p className="mt-1 text-lg font-medium">{account.price}</p>
                  <p className="mt-1 text-sm text-zinc-600">
                    Crie seus anúncios e assine para colocá-los no ar. Cancele quando quiser.
                  </p>
                  <div className="mt-4 flex flex-wrap items-center gap-3">
                    <label className="text-sm text-zinc-700">
                      Anúncios:{" "}
                      <input
                        type="number"
                        min={1}
                        max={50}
                        value={quantity}
                        onChange={(e) => setQuantity(Math.max(1, Math.min(50, Number(e.target.value) || 1)))}
                        className="w-20 rounded-lg border border-zinc-300 px-2 py-1"
                      />
                    </label>
                    <button type="button" className={primary} onClick={() => pay("/billing/checkout")} disabled={busy}>
                      Assinar e colocar no ar
                    </button>
                  </div>
                </>
              )}
            </section>

            <section className="mt-8">
              <div className="mb-4 flex items-center justify-between">
                <h2 className="text-xl font-semibold">Seus anúncios</h2>
                {!form && (
                  <button type="button" className={secondary} onClick={() => setForm({ ...EMPTY_FORM })}>
                    + Novo anúncio
                  </button>
                )}
              </div>

              {form && (
                <form onSubmit={saveAd} className="mb-6 space-y-3 rounded-2xl border border-blue-100 bg-blue-50/40 p-5">
                  <input className={input} required maxLength={70} placeholder="Título (até 70 letras)" value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} />
                  <input className={input} required placeholder="Endereço do seu site (ex.: minhaloja.com.br)" value={form.url} onChange={(e) => setForm({ ...form, url: e.target.value })} />
                  <textarea className={input} maxLength={160} rows={2} placeholder="Texto do anúncio (até 160 letras)" value={form.description} onChange={(e) => setForm({ ...form, description: e.target.value })} />
                  <input className={input} required placeholder="Palavras-chave separadas por vírgula (até 10). Ex.: camisa palmeiras, loja de futebol" value={form.keywords} onChange={(e) => setForm({ ...form, keywords: e.target.value })} />
                  <label className="flex items-center gap-2 text-sm text-zinc-700">
                    <input type="checkbox" checked={form.active} onChange={(e) => setForm({ ...form, active: e.target.checked })} />
                    Anúncio ligado
                  </label>
                  <div className="flex gap-3">
                    <button className={primary} disabled={busy}>Salvar</button>
                    <button type="button" className={secondary} onClick={() => setForm(null)}>Cancelar</button>
                  </div>
                </form>
              )}

              {account.ads.length === 0 && !form ? (
                <p className="text-zinc-500">Nenhum anúncio ainda. Clique em “Novo anúncio”.</p>
              ) : (
                <div className="space-y-4">
                  {account.ads.map((ad, i) => (
                    <article key={ad.id} className="rounded-2xl border border-zinc-200 p-5">
                      <p className="mb-1 flex flex-wrap items-center gap-2 text-sm text-zinc-500">
                        <span className="rounded bg-amber-100 px-1.5 py-0.5 text-xs font-semibold text-amber-900">Patrocinado</span>
                        {!ad.active ? (
                          <span className="text-zinc-400">desligado</span>
                        ) : account.active && i < account.slots ? (
                          <span className="text-green-700">no ar</span>
                        ) : (
                          <span className="text-amber-700">{account.active ? "sem vaga na assinatura" : "aguardando assinatura"}</span>
                        )}
                      </p>
                      <p className="text-lg font-medium text-blue-700">{ad.title}</p>
                      <p className="text-sm text-zinc-500">{ad.url}</p>
                      {ad.description && <p className="mt-1 text-zinc-700">{ad.description}</p>}
                      <p className="mt-2 text-xs text-zinc-500">Palavras: {ad.keywords.join(", ")}</p>
                      <p className="mt-1 text-xs text-zinc-500">
                        {ad.impressions.toLocaleString("pt-BR")} exibições · {ad.clicks.toLocaleString("pt-BR")} cliques
                      </p>
                      <div className="mt-3 flex gap-3 text-sm">
                        <button
                          type="button"
                          className="text-blue-700 hover:underline"
                          onClick={() => setForm({ id: ad.id, title: ad.title, url: ad.url, description: ad.description, keywords: ad.keywords.join(", "), active: ad.active })}
                        >
                          Editar
                        </button>
                        <button type="button" className="text-red-700 hover:underline" onClick={() => removeAd(ad.id)}>
                          Apagar
                        </button>
                      </div>
                    </article>
                  ))}
                </div>
              )}
            </section>
          </>
        )}
      </div>
    </main>
  );
}
