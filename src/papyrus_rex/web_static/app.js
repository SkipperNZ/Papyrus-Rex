const state = {
  instances: [], instance: null, tags: [], selectedTags: new Set(), minScore: 0,
  sort: "newest", query: "", offset: 0, limit: 36, total: 0, loading: false,
  article: null, conversationId: null,
};

const el = (id) => document.getElementById(id);
const escapeHtml = (value = "") => String(value).replace(/[&<>'"]/g, (char) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;",
}[char]));
const safeUrl = (value) => {
  try {
    const url = new URL(value, window.location.origin);
    return ["http:", "https:"].includes(url.protocol) ? escapeHtml(url.href) : "#";
  } catch (_) { return "#"; }
};

async function api(path, options) {
  const response = await fetch(path, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || "Не удалось выполнить запрос");
  return data;
}

function formatDate(value) {
  if (!value) return "Дата неизвестна";
  return new Intl.DateTimeFormat("ru-RU", { day: "numeric", month: "short", year: "numeric" })
    .format(new Date(value));
}

function scoreMarkup(score) {
  return score === null || score === undefined
    ? '<span class="score unrated">без оценки</span>'
    : `<span class="score">${score}/10</span>`;
}

function renderInstances() {
  el("instanceTabs").innerHTML = state.instances.map((instance) => `
    <button class="instance-tab ${instance.id === state.instance ? "active" : ""}"
      data-instance="${escapeHtml(instance.id)}">${escapeHtml(instance.name)}</button>`).join("");
  el("instanceTabs").querySelectorAll("button").forEach((button) => {
    button.addEventListener("click", () => switchInstance(button.dataset.instance));
  });
  const current = state.instances.find((item) => item.id === state.instance);
  el("collectionStat").textContent = current
    ? `${current.article_count.toLocaleString("ru-RU")} статей в коллекции` : "";
}

function renderTags() {
  el("tagList").innerHTML = state.tags.map((tag) => `
    <button class="tag-chip ${state.selectedTags.has(tag.id) ? "active" : ""}"
      data-tag="${tag.id}" type="button">${escapeHtml(tag.label)} <span>${tag.count}</span></button>`).join("");
  el("tagList").querySelectorAll("button").forEach((button) => {
    button.addEventListener("click", () => {
      const tag = button.dataset.tag;
      state.selectedTags.has(tag) ? state.selectedTags.delete(tag) : state.selectedTags.add(tag);
      renderTags(); loadArticles(true);
    });
  });
}

function renderSkeletons() {
  el("articleGrid").innerHTML = Array.from({ length: 6 }, () => '<div class="skeleton"></div>').join("");
}

function articleCard(article) {
  const tags = article.tags.slice(0, 4).map((tag) =>
    `<button class="card-tag" type="button" data-filter-tag="${tag.id}">${escapeHtml(tag.label)}</button>`
  ).join("");
  return `<article class="article-card" data-article="${article.id}" tabindex="0">
    <div class="card-meta"><span>${escapeHtml(article.source)} · ${formatDate(article.published_at)}</span>${scoreMarkup(article.score)}</div>
    <h2>${escapeHtml(article.title)}</h2>
    <p class="card-description">${escapeHtml(article.description)}</p>
    <div class="card-tags">${tags}</div>
    <div class="card-footer">
      <a href="${safeUrl(article.url)}" target="_blank" rel="noopener" data-original>Первоисточник ↗</a>
      <button class="open-card" type="button">Открыть →</button>
    </div>
  </article>`;
}

function bindCards() {
  el("articleGrid").querySelectorAll("[data-article]").forEach((card) => {
    const open = () => openArticle(Number(card.dataset.article));
    card.addEventListener("click", (event) => {
      if (!event.target.closest("a, [data-filter-tag]")) open();
    });
    card.addEventListener("keydown", (event) => {
      if (event.key === "Enter") open();
    });
  });
  el("articleGrid").querySelectorAll("[data-filter-tag]").forEach((button) => {
    button.addEventListener("click", (event) => {
      event.stopPropagation(); state.selectedTags.add(button.dataset.filterTag); renderTags(); loadArticles(true);
    });
  });
}

async function loadArticles(reset = false) {
  if (state.loading || !state.instance) return;
  state.loading = true;
  if (reset) { state.offset = 0; renderSkeletons(); }
  const params = new URLSearchParams({
    q: state.query, min_score: state.minScore, sort: state.sort,
    limit: state.limit, offset: state.offset,
  });
  state.selectedTags.forEach((tag) => params.append("tags", tag));
  try {
    const data = await api(`/api/instances/${encodeURIComponent(state.instance)}/articles?${params}`);
    state.total = data.total;
    const markup = data.items.map(articleCard).join("");
    if (reset) el("articleGrid").innerHTML = markup;
    else el("articleGrid").insertAdjacentHTML("beforeend", markup);
    state.offset += data.items.length;
    el("resultCount").textContent = `${data.total.toLocaleString("ru-RU")} ${pluralArticles(data.total)}`;
    el("emptyState").hidden = data.total !== 0;
    el("loadMore").hidden = state.offset >= data.total;
    bindCards();
  } catch (error) {
    el("articleGrid").innerHTML = `<div class="empty-state"><strong>Ошибка загрузки</strong><span>${escapeHtml(error.message)}</span></div>`;
  } finally { state.loading = false; }
}

function pluralArticles(count) {
  const mod10 = count % 10, mod100 = count % 100;
  if (mod10 === 1 && mod100 !== 11) return "статья";
  if ([2,3,4].includes(mod10) && ![12,13,14].includes(mod100)) return "статьи";
  return "статей";
}

async function switchInstance(instanceId) {
  if (state.instance === instanceId) return;
  state.instance = instanceId; state.selectedTags.clear(); state.offset = 0;
  renderInstances(); renderSkeletons();
  const data = await api(`/api/instances/${encodeURIComponent(instanceId)}/tags`);
  state.tags = data.tags.sort((a, b) => b.count - a.count); renderTags();
  await loadArticles(true);
}

function detailMarkup(article) {
  const tags = article.tags.map((tag) => `<span class="detail-tag">${escapeHtml(tag.label)}</span>`).join("");
  const tldr = article.tldr?.length ? `<section class="detail-block"><h3>Коротко</h3><ul>${article.tldr.map((x) => `<li>${escapeHtml(x)}</li>`).join("")}</ul></section>` : "";
  const apply = article.how_to_apply ? `<section class="detail-block"><h3>Как мы можем применить это у себя</h3><p>${escapeHtml(article.how_to_apply)}</p></section>` : "";
  const reason = article.judge_reason ? `<section class="detail-block"><h3>Почему такая оценка</h3><p>${escapeHtml(article.judge_reason)}</p></section>` : "";
  const telegram = article.telegram_url ? `<a class="secondary-action" href="${safeUrl(article.telegram_url)}" target="_blank" rel="noopener">Открыть в Telegram ↗</a>` : "";
  return `<div class="detail-kicker"><span>${escapeHtml(article.source)}</span><span>·</span><span>${formatDate(article.published_at)}</span>${scoreMarkup(article.score)}</div>
    <h2 class="detail-title">${escapeHtml(article.title)}</h2>
    <p class="detail-lead">${escapeHtml(article.description)}</p>
    <div class="detail-tags">${tags}</div>
    ${tldr}${apply}${reason}
    <div class="detail-actions"><a class="primary-action" href="${safeUrl(article.url)}" target="_blank" rel="noopener">Читать оригинал ↗</a>${telegram}</div>`;
}

function conversationKey() { return `prex-conversation:${state.instance}:${state.article.id}`; }

function renderMessages(messages) {
  const box = el("chatMessages");
  if (!messages?.length) {
    box.innerHTML = '<div class="chat-intro">Что хотите уточнить? Например: «Какие ограничения были у эксперимента?»</div>';
    return;
  }
  box.innerHTML = messages.map((message) => `<div class="message ${message.role}">${escapeHtml(message.text)}</div>`).join("");
  box.scrollTop = box.scrollHeight;
}

async function openArticle(id) {
  const article = await api(`/api/instances/${encodeURIComponent(state.instance)}/articles/${id}`);
  state.article = article;
  el("articleDetail").innerHTML = detailMarkup(article);
  renderMessages([]);
  state.conversationId = localStorage.getItem(conversationKey());
  el("articleDialog").showModal();
  document.body.style.overflow = "hidden";
  if (state.conversationId) {
    try {
      const data = await api(`/api/instances/${encodeURIComponent(state.instance)}/articles/${id}/conversations/${state.conversationId}`);
      renderMessages(data.messages);
    } catch (_) {
      localStorage.removeItem(conversationKey()); state.conversationId = null;
    }
  }
}

async function askQuestion(event) {
  event.preventDefault();
  if (!state.article) return;
  const input = el("questionInput"), text = input.value.trim();
  if (!text) return;
  const existing = [...el("chatMessages").querySelectorAll(".message")].map((node) => ({
    role: node.classList.contains("user") ? "user" : "assistant", text: node.textContent,
  }));
  renderMessages([...existing, { role: "user", text }, { role: "assistant pending", text: "Изучаю статью…" }]);
  input.value = ""; el("askButton").disabled = true;
  try {
    const data = await api(`/api/instances/${encodeURIComponent(state.instance)}/articles/${state.article.id}/questions`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, conversation_id: state.conversationId }),
    });
    state.conversationId = data.conversation_id;
    localStorage.setItem(conversationKey(), state.conversationId);
    renderMessages(data.messages);
  } catch (error) {
    renderMessages([...existing, { role: "user", text }, { role: "assistant", text: `Не удалось ответить: ${error.message}` }]);
  } finally { el("askButton").disabled = false; input.focus(); }
}

function closeDialog() {
  el("articleDialog").close(); document.body.style.overflow = ""; state.article = null;
}

let searchTimer;
function bindControls() {
  el("searchInput").addEventListener("input", (event) => {
    clearTimeout(searchTimer); searchTimer = setTimeout(() => { state.query = event.target.value; loadArticles(true); }, 280);
  });
  el("ratingInput").addEventListener("input", (event) => {
    state.minScore = Number(event.target.value); el("ratingValue").textContent = state.minScore ? `${state.minScore}+` : "0+";
  });
  el("ratingInput").addEventListener("change", () => loadArticles(true));
  el("sortSelect").addEventListener("change", (event) => { state.sort = event.target.value; loadArticles(true); });
  el("loadMore").addEventListener("click", () => loadArticles(false));
  el("resetFilters").addEventListener("click", () => {
    state.selectedTags.clear(); state.minScore = 0; state.query = "";
    el("searchInput").value = ""; el("ratingInput").value = 0; el("ratingValue").textContent = "0+";
    renderTags(); loadArticles(true);
  });
  el("dialogClose").addEventListener("click", closeDialog);
  el("articleDialog").addEventListener("click", (event) => { if (event.target === el("articleDialog")) closeDialog(); });
  el("articleDialog").addEventListener("close", () => { document.body.style.overflow = ""; });
  el("chatForm").addEventListener("submit", askQuestion);
}

async function init() {
  bindControls(); renderSkeletons();
  try {
    const data = await api("/api/instances"); state.instances = data.instances;
    if (!state.instances.length) throw new Error("Нет настроенных агрегаторов");
    await switchInstance(state.instances[0].id);
  } catch (error) {
    el("articleGrid").innerHTML = `<div class="empty-state"><strong>Каталог недоступен</strong><span>${escapeHtml(error.message)}</span></div>`;
  }
}

init();
