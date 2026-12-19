"use client";

import {
  FormEvent,
  KeyboardEvent,
  ReactNode,
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";

const API_URL = (
  process.env.NEXT_PUBLIC_API_URL || "https://api.ainulon.com"
).replace(/\/$/, "");

const PAGE_SIZE = 10;

type SearchResult = {
  url: string;
  domain?: string;
  title: string | null;
  description: string | null;
  snippet: string;
  score: number;
  language?: string | null;
  published_at?: string | null;
  updated_at?: string | null;
  verified?: boolean;
};

type Sponsored = {
  id: number;
  title: string;
  description: string;
  domain: string;
};

type SearchResponse = {
  query: string;
  sponsored?: Sponsored[];
  count: number;
  results: SearchResult[];
  total?: number;
  total_is_capped?: boolean;
  has_more?: boolean;
  warnings?: string[];
};

type AnswerSource = {
  n: number;
  url: string;
  title: string | null;
  domain: string;
};

type AnswerResponse = {
  answer: string;
  sources: AnswerSource[];
  model?: string;
};

type Filters = {
  time: string;
  lang: string;
  sort: string;
  safe: boolean;
};

const DEFAULT_FILTERS: Filters = {
  time: "",
  lang: "",
  sort: "relevance",
  safe: true,
};

const TIME_OPTIONS = [
  { value: "", label: "Qualquer data" },
  { value: "d", label: "Últimas 24 horas" },
  { value: "w", label: "Última semana" },
  { value: "m", label: "Último mês" },
  { value: "y", label: "Último ano" },
];

const LANG_OPTIONS = [
  { value: "", label: "Qualquer idioma" },
  { value: "pt", label: "Português" },
  { value: "en", label: "Inglês" },
  { value: "es", label: "Espanhol" },
  { value: "fr", label: "Francês" },
  { value: "de", label: "Alemão" },
  { value: "it", label: "Italiano" },
];

const SORT_OPTIONS = [
  { value: "relevance", label: "Mais relevantes" },
  { value: "date", label: "Mais recentes" },
];

const OPERATORS: { example: string; meaning: string }[] = [
  { example: '"frase exata"', meaning: "as palavras juntas, nesta ordem" },
  { example: "-palavra", meaning: "exclui resultados com a palavra" },
  { example: "python OR java", meaning: "qualquer um dos termos" },
  { example: "site:gov.br", meaning: "só deste site ou domínio" },
  { example: "-site:pinterest.com", meaning: "remove um site" },
  { example: "intitle:receita", meaning: "palavra no título" },
  { example: "inurl:blog", meaning: "palavra no endereço" },
  { example: "lang:pt", meaning: "idioma da página" },
  { example: "tld:br", meaning: "domínios .br (ou .pt, .org…)" },
  { example: "after:2025-01", meaning: "a partir da data (depois:)" },
  { example: "before:2025-12-31", meaning: "antes da data (antes:)" },
];

function renderSnippet(snippet: string): ReactNode[] {
  const parts = snippet.split(/(<mark>.*?<\/mark>)/gi);

  return parts.map((part, index) => {
    const match = part.match(/^<mark>(.*?)<\/mark>$/i);

    if (match) {
      return (
        <mark
          key={index}
          className="rounded bg-yellow-100 px-0.5 text-inherit"
        >
          {match[1]}
        </mark>
      );
    }

    return <span key={index}>{part}</span>;
  });
}

function renderAnswer(text: string, sources: AnswerSource[]): ReactNode[] {
  const parts = text.split(/(\[\d{1,2}\])/g);

  return parts.map((part, index) => {
    const match = part.match(/^\[(\d{1,2})\]$/);

    if (match) {
      const source = sources.find((item) => item.n === Number(match[1]));

      if (source) {
        return (
          <a
            key={index}
            href={source.url}
            target="_blank"
            rel="noreferrer noopener"
            referrerPolicy="no-referrer"
            title={source.title || source.domain}
            className="mx-0.5 inline-flex h-5 min-w-5 items-center justify-center rounded-full bg-blue-100 px-1.5 align-text-top text-xs font-semibold text-blue-800 no-underline hover:bg-blue-200"
          >
            {source.n}
          </a>
        );
      }
    }

    return <span key={index}>{part}</span>;
  });
}

function domainOf(result: SearchResult): string {
  if (result.domain) return result.domain;

  try {
    return new URL(result.url).hostname.replace(/^www\./, "");
  } catch {
    return result.url;
  }
}

function formatDate(value?: string | null): string | null {
  if (!value) return null;

  const date = new Date(value);

  if (Number.isNaN(date.getTime())) return null;

  return date.toLocaleDateString("pt-BR", {
    day: "2-digit",
    month: "short",
    year: "numeric",
  });
}

function readHash(): { query: string; page: number; filters: Filters } | null {
  if (typeof window === "undefined" || window.location.hash.length < 2) {
    return null;
  }

  const params = new URLSearchParams(window.location.hash.slice(1));
  const query = params.get("q") || "";

  if (!query) return null;

  return {
    query,
    page: Math.max(1, Number(params.get("page")) || 1),
    filters: {
      time: params.get("time") || "",
      lang: params.get("lang") || "",
      sort: params.get("sort") === "date" ? "date" : "relevance",
      safe: params.get("safe") !== "0",
    },
  };
}

// A consulta vai no "#" do endereço: o navegador nunca envia essa parte
// para o servidor, então ela não aparece em logs, mas o link continua
// podendo ser salvo e compartilhado.
function writeHash(query: string, page: number, filters: Filters) {
  const params = new URLSearchParams({ q: query });

  if (page > 1) params.set("page", String(page));
  if (filters.time) params.set("time", filters.time);
  if (filters.lang) params.set("lang", filters.lang);
  if (filters.sort !== "relevance") params.set("sort", filters.sort);
  if (!filters.safe) params.set("safe", "0");

  const hash = `#${params.toString()}`;

  if (window.location.hash !== hash) {
    window.history.pushState(null, "", hash);
  }
}

function buildBody(query: string, page: number, filters: Filters) {
  const body: Record<string, string | number | boolean> = {
    q: query,
    page,
    limit: PAGE_SIZE,
    sort: filters.sort,
    safe: filters.safe,
  };

  if (filters.time) body.time = filters.time;
  if (filters.lang) body.lang = filters.lang;

  return body;
}

async function fetchSearch(
  query: string,
  page: number,
  filters: Filters,
  signal: AbortSignal
): Promise<SearchResponse> {
  const body = buildBody(query, page, filters);

  // POST mantém a consulta fora de URLs e logs de acesso.
  const response = await fetch(`${API_URL}/search`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    referrerPolicy: "no-referrer",
    signal,
  });

  if (response.status === 405 || response.status === 404) {
    // Servidor ainda na versão antiga: usa GET.
    const params = new URLSearchParams();

    Object.entries(body).forEach(([key, value]) => {
      params.set(key, String(value));
    });

    const fallback = await fetch(`${API_URL}/search?${params.toString()}`, {
      referrerPolicy: "no-referrer",
      signal,
    });

    if (!fallback.ok) throw new Error("Erro ao pesquisar");

    return fallback.json();
  }

  if (!response.ok) {
    const detail = await response.json().catch(() => null);
    throw new Error(
      typeof detail?.detail === "string" ? detail.detail : "Erro ao pesquisar"
    );
  }

  return response.json();
}

export default function Home() {
  const [query, setQuery] = useState("");
  const [activeQuery, setActiveQuery] = useState("");
  const [filters, setFilters] = useState<Filters>(DEFAULT_FILTERS);
  const [page, setPage] = useState(1);
  const [results, setResults] = useState<SearchResult[]>([]);
  const [sponsored, setSponsored] = useState<Sponsored[]>([]);
  const [total, setTotal] = useState(0);
  const [totalCapped, setTotalCapped] = useState(false);
  const [hasMore, setHasMore] = useState(false);
  const [warnings, setWarnings] = useState<string[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [searched, setSearched] = useState(false);
  const [showHelp, setShowHelp] = useState(false);

  const [answer, setAnswer] = useState<AnswerResponse | null>(null);
  const [answerLoading, setAnswerLoading] = useState(false);
  const [aiAvailable, setAiAvailable] = useState(true);

  const [suggestions, setSuggestions] = useState<string[]>([]);
  const [highlighted, setHighlighted] = useState(-1);

  const searchAbort = useRef<AbortController | null>(null);
  const answerAbort = useRef<AbortController | null>(null);
  const suggestTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const skipSuggest = useRef(false);

  const loadAnswer = useCallback(
    async (term: string, currentFilters: Filters) => {
      answerAbort.current?.abort();

      if (!aiAvailable) return;

      const controller = new AbortController();
      answerAbort.current = controller;
      setAnswer(null);
      setAnswerLoading(true);

      try {
        const body = buildBody(term, 1, currentFilters);
        delete body.page;
        delete body.limit;

        const response = await fetch(`${API_URL}/answer`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
          referrerPolicy: "no-referrer",
          signal: controller.signal,
        });

        if (response.status === 404 || response.status === 405) {
          setAiAvailable(false);
          return;
        }

        if (!response.ok) return;

        const data: AnswerResponse = await response.json();

        if (data.answer) setAnswer(data);
      } catch {
        // Sem resposta de IA: os resultados continuam funcionando.
      } finally {
        if (answerAbort.current === controller) setAnswerLoading(false);
      }
    },
    [aiAvailable]
  );

  const runSearch = useCallback(
    async (
      term: string,
      targetPage: number,
      currentFilters: Filters,
      updateHash = true
    ) => {
      const cleanTerm = term.trim();

      if (!cleanTerm) return;

      searchAbort.current?.abort();
      const controller = new AbortController();
      searchAbort.current = controller;

      setLoading(true);
      setSearched(true);
      setError(null);
      setSuggestions([]);
      setActiveQuery(cleanTerm);
      setPage(targetPage);

      if (updateHash) writeHash(cleanTerm, targetPage, currentFilters);

      if (targetPage === 1) {
        loadAnswer(cleanTerm, currentFilters);
      }

      try {
        const data = await fetchSearch(
          cleanTerm,
          targetPage,
          currentFilters,
          controller.signal
        );

        setResults(data.results || []);
        setSponsored(data.sponsored || []);
        setTotal(data.total ?? data.count ?? 0);
        setTotalCapped(Boolean(data.total_is_capped));
        setHasMore(
          data.has_more ?? (data.results || []).length >= PAGE_SIZE
        );
        setWarnings(data.warnings || []);
        window.scrollTo({ top: 0, behavior: "smooth" });
      } catch (caught) {
        if ((caught as Error).name === "AbortError") return;
        setResults([]);
        setSponsored([]);
        setTotal(0);
        setHasMore(false);
        setError((caught as Error).message || "Erro ao pesquisar");
      } finally {
        if (searchAbort.current === controller) setLoading(false);
      }
    },
    [loadAnswer]
  );

  // Abre buscas compartilhadas (#q=...) e responde ao botão Voltar.
  useEffect(() => {
    function fromHash() {
      const state = readHash();

      if (!state) return;

      skipSuggest.current = true;
      setQuery(state.query);
      setFilters(state.filters);
      runSearch(state.query, state.page, state.filters, false);
    }

    fromHash();
    window.addEventListener("popstate", fromHash);

    return () => window.removeEventListener("popstate", fromHash);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Sugestões enquanto digita (títulos do próprio índice, sem rastreio).
  useEffect(() => {
    if (suggestTimer.current) clearTimeout(suggestTimer.current);

    if (skipSuggest.current) {
      skipSuggest.current = false;
      return;
    }

    const term = query.trim();

    if (term.length < 2 || term === activeQuery) {
      setSuggestions([]);
      return;
    }

    const controller = new AbortController();

    suggestTimer.current = setTimeout(async () => {
      try {
        const response = await fetch(
          `${API_URL}/suggest?q=${encodeURIComponent(term)}`,
          { referrerPolicy: "no-referrer", signal: controller.signal }
        );

        if (!response.ok) return;

        const data: { suggestions?: string[] } = await response.json();
        setSuggestions((data.suggestions || []).slice(0, 8));
        setHighlighted(-1);
      } catch {
        // Sugestão é opcional.
      }
    }, 220);

    return () => controller.abort();
  }, [query, activeQuery]);

  function handleSubmit(event: FormEvent) {
    event.preventDefault();

    const term =
      highlighted >= 0 && suggestions[highlighted]
        ? suggestions[highlighted]
        : query;

    if (term !== query) {
      skipSuggest.current = true;
      setQuery(term);
    }

    runSearch(term, 1, filters);
  }

  function handleKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (!suggestions.length) return;

    if (event.key === "ArrowDown") {
      event.preventDefault();
      setHighlighted((value) => (value + 1) % suggestions.length);
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      setHighlighted((value) =>
        value <= 0 ? suggestions.length - 1 : value - 1
      );
    } else if (event.key === "Escape") {
      setSuggestions([]);
    }
  }

  function pickSuggestion(value: string) {
    skipSuggest.current = true;
    setQuery(value);
    runSearch(value, 1, filters);
  }

  function changeFilter<K extends keyof Filters>(key: K, value: Filters[K]) {
    const next = { ...filters, [key]: value };
    setFilters(next);

    if (activeQuery) runSearch(activeQuery, 1, next);
  }

  function goHome() {
    searchAbort.current?.abort();
    answerAbort.current?.abort();
    setQuery("");
    setActiveQuery("");
    setResults([]);
    setAnswer(null);
    setSearched(false);
    setFilters(DEFAULT_FILTERS);
    window.history.pushState(null, "", window.location.pathname);
  }

  const selectClass =
    "rounded-full border border-zinc-300 bg-white px-3 py-2 text-sm text-zinc-700 hover:border-zinc-400 focus:border-blue-500 focus:outline-none";

  return (
    <main className="relative min-h-screen bg-white text-zinc-900">
      <a
        href="/anunciar"
        className="absolute right-4 top-4 z-20 rounded-full border border-zinc-300 bg-white px-4 py-2 text-sm font-medium text-zinc-700 hover:bg-zinc-50"
      >
        Entrar · Anunciar
      </a>
      <div
        className={`mx-auto flex max-w-3xl flex-col px-5 ${
          searched ? "pt-8" : "min-h-screen justify-center"
        }`}
      >
        <div className={searched ? "mb-5" : "mb-8 text-center"}>
          <button
            type="button"
            onClick={goHome}
            aria-label="Ainulon — página inicial"
            className={searched ? "" : "mx-auto block"}
          >
            <img
              src="/ainulon-logo.png"
              alt="Ainulon"
              className={searched ? "h-auto w-36" : "mx-auto h-auto w-72"}
            />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="relative w-full" role="search">
          <div className="flex overflow-hidden rounded-full border border-zinc-300 bg-white shadow-sm transition focus-within:shadow-md">
            <label htmlFor="ainulon-q" className="sr-only">
              Pesquisar
            </label>
            <input
              id="ainulon-q"
              type="search"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              onKeyDown={handleKeyDown}
              onBlur={() => setTimeout(() => setSuggestions([]), 150)}
              placeholder="Pesquise na web com privacidade"
              autoComplete="off"
              autoCapitalize="off"
              spellCheck={false}
              aria-autocomplete="list"
              aria-controls="ainulon-suggestions"
              className="min-w-0 flex-1 px-6 py-4 text-lg outline-none"
            />

            <button
              type="submit"
              className="px-6 font-medium text-zinc-700 hover:bg-zinc-50"
            >
              Buscar
            </button>
          </div>

          {suggestions.length > 0 && (
            <ul
              id="ainulon-suggestions"
              role="listbox"
              className="absolute left-0 right-0 z-10 mt-2 overflow-hidden rounded-2xl border border-zinc-200 bg-white py-2 shadow-lg"
            >
              {suggestions.map((item, index) => (
                <li key={item} role="option" aria-selected={index === highlighted}>
                  <button
                    type="button"
                    onMouseDown={(event) => event.preventDefault()}
                    onClick={() => pickSuggestion(item)}
                    className={`block w-full truncate px-6 py-2.5 text-left text-zinc-800 ${
                      index === highlighted ? "bg-zinc-100" : "hover:bg-zinc-50"
                    }`}
                  >
                    {item}
                  </button>
                </li>
              ))}
            </ul>
          )}
        </form>

        <div className="mt-4 flex flex-wrap items-center gap-2">
          <label className="sr-only" htmlFor="filter-time">
            Período
          </label>
          <select
            id="filter-time"
            value={filters.time}
            onChange={(event) => changeFilter("time", event.target.value)}
            className={selectClass}
          >
            {TIME_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>

          <label className="sr-only" htmlFor="filter-lang">
            Idioma
          </label>
          <select
            id="filter-lang"
            value={filters.lang}
            onChange={(event) => changeFilter("lang", event.target.value)}
            className={selectClass}
          >
            {LANG_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>

          <label className="sr-only" htmlFor="filter-sort">
            Ordenar
          </label>
          <select
            id="filter-sort"
            value={filters.sort}
            onChange={(event) => changeFilter("sort", event.target.value)}
            className={selectClass}
          >
            {SORT_OPTIONS.map((option) => (
              <option key={option.value} value={option.value}>
                {option.label}
              </option>
            ))}
          </select>

          <label className="flex cursor-pointer items-center gap-2 rounded-full border border-zinc-300 px-3 py-2 text-sm text-zinc-700 hover:border-zinc-400">
            <input
              type="checkbox"
              checked={filters.safe}
              onChange={(event) => changeFilter("safe", event.target.checked)}
              className="accent-blue-600"
            />
            Busca segura
          </label>

          <button
            type="button"
            onClick={() => setShowHelp((value) => !value)}
            aria-expanded={showHelp}
            className="rounded-full px-3 py-2 text-sm font-medium text-blue-700 hover:bg-blue-50"
          >
            {showHelp ? "Fechar operadores" : "Operadores de busca"}
          </button>
        </div>

        {showHelp && (
          <section className="mt-4 rounded-2xl border border-zinc-200 bg-zinc-50 p-5">
            <h2 className="mb-3 text-sm font-semibold text-zinc-800">
              Combine na própria busca
            </h2>
            <dl className="grid gap-x-6 gap-y-2 text-sm sm:grid-cols-2">
              {OPERATORS.map((item) => (
                <div key={item.example} className="flex flex-wrap gap-x-2">
                  <dt>
                    <code className="rounded bg-white px-1.5 py-0.5 text-blue-800 ring-1 ring-zinc-200">
                      {item.example}
                    </code>
                  </dt>
                  <dd className="text-zinc-600">{item.meaning}</dd>
                </div>
              ))}
            </dl>
          </section>
        )}

        {searched && (
          <section className="mt-6 pb-16" aria-live="polite">
            {(answerLoading || answer) && page === 1 && (
              <div className="mb-8 rounded-2xl border border-blue-100 bg-blue-50/60 p-5">
                <p className="mb-2 flex items-center gap-2 text-sm font-semibold text-blue-900">
                  <svg
                    aria-hidden="true"
                    viewBox="0 0 24 24"
                    className="h-4 w-4"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="2"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  >
                    <path d="M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9z" />
                  </svg>
                  Resposta da IA
                </p>

                {answerLoading && !answer ? (
                  <div className="space-y-2" aria-label="Gerando resposta">
                    <div className="h-3 w-11/12 animate-pulse rounded bg-blue-100" />
                    <div className="h-3 w-4/5 animate-pulse rounded bg-blue-100" />
                    <div className="h-3 w-2/3 animate-pulse rounded bg-blue-100" />
                  </div>
                ) : answer ? (
                  <>
                    <p className="whitespace-pre-line leading-7 text-zinc-800">
                      {renderAnswer(answer.answer, answer.sources)}
                    </p>
                    {answer.sources.length > 0 && (
                      <ol className="mt-4 flex flex-wrap gap-2 text-xs">
                        {answer.sources.map((source) => (
                          <li key={source.n}>
                            <a
                              href={source.url}
                              target="_blank"
                              rel="noreferrer noopener"
                              referrerPolicy="no-referrer"
                              className="inline-flex max-w-64 items-center gap-1.5 rounded-full bg-white px-3 py-1.5 text-zinc-700 ring-1 ring-zinc-200 hover:ring-zinc-300"
                            >
                              <span className="font-semibold text-blue-800">
                                {source.n}
                              </span>
                              <span className="truncate">{source.domain}</span>
                            </a>
                          </li>
                        ))}
                      </ol>
                    )}
                    <p className="mt-3 text-xs text-zinc-500">
                      Gerada a partir das páginas acima, num servidor próprio.
                      Confira nas fontes.
                    </p>
                  </>
                ) : null}
              </div>
            )}

            {warnings.length > 0 && (
              <p className="mb-4 text-sm text-amber-700">
                {warnings.join(" · ")}
              </p>
            )}

            {!loading && sponsored.length > 0 && (
              <div className="mb-8 space-y-5 rounded-2xl border border-amber-100 bg-amber-50/50 p-5">
                {sponsored.map((ad) => (
                  <article key={ad.id}>
                    <p className="mb-1 flex items-center gap-2 text-sm text-zinc-500">
                      <span className="rounded bg-amber-100 px-1.5 py-0.5 text-xs font-semibold text-amber-900">
                        Patrocinado
                      </span>
                      <span className="truncate">{ad.domain}</span>
                    </p>
                    <a
                      href={`${API_URL}/go/${ad.id}`}
                      target="_blank"
                      rel="noreferrer noopener sponsored"
                      referrerPolicy="no-referrer"
                      className="text-xl font-medium text-blue-700 hover:underline"
                    >
                      {ad.title}
                    </a>
                    {ad.description && <p className="mt-1 leading-6 text-zinc-700">{ad.description}</p>}
                  </article>
                ))}
              </div>
            )}

            {loading ? (
              <p className="text-zinc-500">Pesquisando...</p>
            ) : error ? (
              <p className="text-red-700">{error}</p>
            ) : results.length === 0 ? (
              <div className="text-zinc-600">
                <p>
                  Nenhum resultado para <strong>{activeQuery}</strong>.
                </p>
                <p className="mt-2 text-sm text-zinc-500">
                  Tente outras palavras, menos filtros ou remova as aspas.
                </p>
              </div>
            ) : (
              <>
                <p className="mb-6 text-sm text-zinc-500">
                  {totalCapped ? "Mais de " : "Cerca de "}
                  {total.toLocaleString("pt-BR")} resultado
                  {total === 1 ? "" : "s"}
                  {page > 1 ? ` · página ${page}` : ""}
                </p>

                <div className="space-y-8">
                  {results.map((result) => {
                    const date = formatDate(
                      result.published_at || result.updated_at
                    );

                    return (
                      <article key={result.url}>
                        <p className="mb-1 flex min-w-0 items-center gap-2 text-sm text-zinc-500">
                          <span className="truncate">{domainOf(result)}</span>
                          {result.verified && (
                            <span
                              title="Site com dono verificado"
                              className="inline-flex shrink-0 items-center gap-1 rounded-full bg-blue-50 px-2 py-0.5 text-xs font-medium text-blue-800"
                            >
                              <svg
                                aria-hidden="true"
                                viewBox="0 0 24 24"
                                className="h-3 w-3"
                                fill="none"
                                stroke="currentColor"
                                strokeWidth="3"
                                strokeLinecap="round"
                                strokeLinejoin="round"
                              >
                                <path d="M5 12l5 5L19 7" />
                              </svg>
                              Verificado
                            </span>
                          )}
                          {date && (
                            <span className="shrink-0 text-zinc-400">
                              · {date}
                            </span>
                          )}
                          {result.language && result.language !== "und" && (
                            <span className="shrink-0 rounded bg-zinc-100 px-1.5 text-xs uppercase text-zinc-500">
                              {result.language}
                            </span>
                          )}
                        </p>

                        <a
                          href={result.url}
                          target="_blank"
                          rel="noreferrer noopener"
                          referrerPolicy="no-referrer"
                          className="text-xl font-medium text-blue-700 hover:underline"
                        >
                          {result.title || result.url}
                        </a>

                        <p className="mt-2 leading-6 text-zinc-700">
                          {renderSnippet(result.snippet || result.description || "")}
                        </p>
                      </article>
                    );
                  })}
                </div>

                {(page > 1 || hasMore) && (
                  <nav
                    className="mt-12 flex items-center justify-between"
                    aria-label="Páginas"
                  >
                    <button
                      type="button"
                      disabled={page <= 1}
                      onClick={() => runSearch(activeQuery, page - 1, filters)}
                      className="rounded-full border border-zinc-300 px-5 py-2.5 text-sm font-medium text-zinc-700 hover:bg-zinc-50 disabled:invisible"
                    >
                      ← Anterior
                    </button>
                    <span className="text-sm text-zinc-500">Página {page}</span>
                    <button
                      type="button"
                      disabled={!hasMore}
                      onClick={() => runSearch(activeQuery, page + 1, filters)}
                      className="rounded-full border border-zinc-300 px-5 py-2.5 text-sm font-medium text-zinc-700 hover:bg-zinc-50 disabled:invisible"
                    >
                      Próxima →
                    </button>
                  </nav>
                )}
              </>
            )}
          </section>
        )}

        <footer
          className={`text-center text-sm text-zinc-500 ${
            searched ? "border-t border-zinc-100 py-6" : "mt-6"
          }`}
        >
          {!searched && <p>Busca inteligente. Privacidade por princípio.</p>}
          <p className={searched ? "" : "mt-2"}>
            Sem cookies · Sem histórico · Sem rastreamento ·{" "}
            <a href="/privacidade" className="text-blue-700 hover:underline">
              Privacidade
            </a>{" "}
            ·{" "}
            <a href="/sites" className="text-blue-700 hover:underline">
              Cadastre seu site
            </a>{" "}
            ·{" "}
            <a href="/anunciar" className="font-medium text-blue-700 hover:underline">
              Anuncie no Ainulon
            </a>
          </p>
        </footer>
      </div>
    </main>
  );
}
