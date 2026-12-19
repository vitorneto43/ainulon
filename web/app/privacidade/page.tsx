import type { Metadata } from "next";

export const metadata: Metadata = {
  title: "Privacidade — Ainulon",
  description: "Como o Ainulon protege suas buscas.",
};

const PROMISES = [
  {
    title: "Não guardamos o que você pesquisa",
    text: "As consultas não são gravadas em banco de dados, arquivo ou log. A API roda com o registro de acessos desligado.",
  },
  {
    title: "Não guardamos seu IP",
    text: "Para evitar abuso, contamos requisições por minuto usando um código embaralhado do IP com uma chave aleatória que fica só na memória e muda a cada hora. Não dá para voltar ao IP a partir dele, e nada disso é salvo.",
  },
  {
    title: "Sem cookies e sem perfil",
    text: "O Ainulon não cria cookies, não monta histórico e não cruza suas buscas para personalizar anúncios ou resultados.",
  },
  {
    title: "Anúncios sem rastreamento",
    text: "Anúncios patrocinados aparecem só pelas palavras da busca, nunca pelo seu perfil. Contamos apenas quantas vezes cada anúncio foi exibido e clicado, sem saber quem viu ou clicou. O login existe só para anunciantes e fica guardado no próprio navegador, sem cookies.",
  },
  {
    title: "Sua busca não vaza para os sites",
    text: "Ao abrir um resultado, o site de destino não recebe a sua pesquisa: os links saem sem referer.",
  },
  {
    title: "A consulta fica fora dos endereços",
    text: "A busca é enviada no corpo da requisição, e não na URL. Para compartilhar uma busca, ela fica depois do # no endereço, parte que o navegador nunca envia ao servidor.",
  },
  {
    title: "IA no nosso servidor",
    text: "As respostas com IA são geradas por um modelo que roda na infraestrutura do Ainulon, a partir das páginas do nosso próprio índice. Sua pergunta não é enviada a empresas de IA.",
  },
];

export default function PrivacyPage() {
  return (
    <main className="min-h-screen bg-white text-zinc-900">
      <div className="mx-auto max-w-2xl px-6 py-16">
        <a href="/" className="text-sm font-medium text-blue-700 hover:underline">
          ← Voltar para a busca
        </a>

        <h1 className="mt-8 text-4xl font-semibold tracking-tight">
          Privacidade por princípio
        </h1>
        <p className="mt-4 text-lg leading-8 text-zinc-600">
          O Ainulon foi feito para buscar sem vigiar. Estas são as regras que o
          código segue, e o código é aberto para qualquer pessoa conferir.
        </p>

        <div className="mt-10 space-y-8">
          {PROMISES.map((item) => (
            <section key={item.title}>
              <h2 className="text-lg font-semibold">{item.title}</h2>
              <p className="mt-2 leading-7 text-zinc-700">{item.text}</p>
            </section>
          ))}
        </div>

        <section className="mt-12 rounded-2xl bg-zinc-50 p-6">
          <h2 className="text-lg font-semibold">Confira você mesmo</h2>
          <p className="mt-2 leading-7 text-zinc-700">
            O código do buscador está em{" "}
            <a
              href="https://github.com/vitorneto43/ainulon"
              className="text-blue-700 hover:underline"
              rel="noreferrer noopener"
            >
              github.com/vitorneto43/ainulon
            </a>
            . Dúvidas:{" "}
            <a
              href="mailto:veiganeto46@gmail.com"
              className="text-blue-700 hover:underline"
            >
              veiganeto46@gmail.com
            </a>
            .
          </p>
        </section>
      </div>
    </main>
  );
}
