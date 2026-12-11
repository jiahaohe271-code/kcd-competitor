const state = { report: null, productIndex: 0, matchIndex: 0, variantIndex: null };
const $ = id => document.getElementById(id);
const escapeHtml = value => String(value ?? "").replace(/[&<>'"]/g, char => ({"&":"&amp;","<":"&lt;",">":"&gt;","'":"&#39;",'"':"&quot;"}[char]));
const unique = values => [...new Set(values || [])];

function safeUrl(value) {
  try {
    const url = new URL(value, location.origin);
    return ["http:", "https:"].includes(url.protocol) ? url.href : "";
  } catch { return ""; }
}

function imageMarkup(src, name, kcd = false) {
  const external = kcd ? "" : safeUrl(src);
  const url = kcd ? "/" + String(src).replace(/^\//, "") : (external ? "/api/image?url=" + encodeURIComponent(external) : "");
  if (!url) return '<div class="image-placeholder">暂无产品图</div>';
  return `<img class="product-image" src="${escapeHtml(url)}" alt="${escapeHtml(name)}">`;
}

document.addEventListener("error", event => {
  if (event.target.tagName !== "IMG") return;
  const placeholder = document.createElement("div");
  placeholder.className = "image-placeholder";
  placeholder.textContent = "图片无法加载";
  event.target.replaceWith(placeholder);
}, true);

async function api(path, options) {
  const response = await fetch(path, options);
  let payload;
  try { payload = await response.json(); } catch { throw new Error(`服务返回异常（HTTP ${response.status}）`); }
  if (!response.ok) throw new Error(payload.error || `请求失败（HTTP ${response.status}）`);
  return payload;
}

function switchTab(name) {
  const urlActive = name === "url";
  $("urlTab").classList.toggle("active", urlActive);
  $("htmlTab").classList.toggle("active", !urlActive);
  $("urlTab").setAttribute("aria-selected", String(urlActive));
  $("htmlTab").setAttribute("aria-selected", String(!urlActive));
  $("urlPanel").hidden = !urlActive;
  $("htmlPanel").hidden = urlActive;
  hideError();
}

function setLoading(active, htmlMode = false) {
  $("progress").hidden = !active;
  $("analyzeButton").disabled = active;
  $("htmlAnalyzeButton").disabled = active;
  $("demoButton").disabled = active;
  if (active) {
    $("progressTitle").textContent = htmlMode ? "正在解析 HTML" : "正在读取竞品网页";
    $("progressText").textContent = htmlMode ? "提取产品参数并匹配 KCD 同类型号。" : (Number($("maxPages").value) > 12 ? "正在全站展开分类、分页和详情链接，并计算产品外观，可能需要数分钟。" : "逐页识别产品与参数，页数较多时请稍候。");
    $("progressFill").style.width = "0%";
    $("progressStats").textContent = "";
  }
}

function updateProgress(progress) {
  const stage = progress.stage || "crawl";
  const fetched = Number(progress.pages_fetched) || 0;
  const total = Number(progress.total_pages) || 0;
  const products = Number(progress.products) || 0;
  if (progress.message) $("progressText").textContent = progress.message;
  if (stage === "matching") {
    const analyzed = Number(progress.analyzed) || 0;
    const totalProducts = Number(progress.total_products) || products || 1;
    $("progressTitle").textContent = "正在分析产品并匹配型号";
    $("progressFill").style.width = (95 + Math.min(4.5, (analyzed / totalProducts) * 4.5)) + "%";
    $("progressStats").textContent = `正在分析 ${analyzed}/${totalProducts} 个产品 · 已识别 ${totalProducts} 个目录内产品`;
  } else if (stage === "appearance") {
    $("progressTitle").textContent = "正在计算产品外观";
    $("progressFill").style.width = "95%";
    $("progressStats").textContent = `已识别 ${products} 个目录内产品，正在生成对比报告…`;
  } else {
    $("progressTitle").textContent = "正在读取竞品网页";
    $("progressFill").style.width = (total > 0 ? Math.min(90, Math.round((fetched / total) * 90)) : 0) + "%";
    $("progressStats").textContent = `已读取 ${fetched}/${total} 页 · 已识别 ${products} 个目录内产品`;
  }
}

async function analyzeStream(payload, onProgress) {
  async function attempt() {
    const response = await fetch("/api/analyze-stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (!response.ok || !response.body) {
      let detail = "";
      try { detail = (await response.json()).error; } catch {}
      const error = new Error(detail || `请求失败（HTTP ${response.status}）`);
      error.retryable = !detail;
      throw error;
    }
    const reader = response.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";
    let result = null;
    try {
      while (result === null) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const chunks = buffer.split("\n\n");
        buffer = chunks.pop() || "";
        for (const chunk of chunks) {
          let event = "message";
          const dataLines = [];
          for (const line of chunk.split("\n")) {
            if (line.startsWith("event:")) event = line.slice(6).trim();
            else if (line.startsWith("data:")) dataLines.push(line.slice(5).trim());
          }
          if (!dataLines.length) continue;
          const data = JSON.parse(dataLines.join("\n"));
          if (event === "progress") onProgress(data);
          else if (event === "result") { result = data; break; }
          else if (event === "error") {
            const businessError = new Error(data.error || "分析失败");
            businessError.retryable = false;
            throw businessError;
          }
        }
      }
    } finally {
      reader.cancel().catch(() => {});
    }
    if (!result) {
      const error = new Error("连接中断，未收到分析结果");
      error.retryable = true;
      throw error;
    }
    return result;
  }

  const maxAttempts = 3;
  let lastError = null;
  for (let attemptIndex = 1; attemptIndex <= maxAttempts; attemptIndex++) {
    try {
      return await attempt();
    } catch (error) {
      lastError = error;
      if (error.retryable === false || attemptIndex === maxAttempts) throw error;
      onProgress({
        stage: "crawl",
        message: `网络连接中断，正在自动重试（第 ${attemptIndex + 1}/${maxAttempts} 次）…`,
      });
      await new Promise(resolve => setTimeout(resolve, 2000));
    }
  }
  throw lastError;
}

async function postWithRetry(path, body, retries = 4) {
  for (let attempt = 0; attempt <= retries; attempt++) {
    try {
      return await api(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
    } catch (error) {
      if (attempt === retries) throw error;
      await new Promise(resolve => setTimeout(resolve, 2000));
    }
  }
}

async function pollTaskWithRetry(taskId, retries = 6) {
  for (let attempt = 0; attempt <= retries; attempt++) {
    try {
      return await api(`/api/task/${encodeURIComponent(taskId)}`);
    } catch (error) {
      // 网关瞬时错误（502/503/520/524 等）：后台任务仍在运行，重试本次轮询即可
      if (attempt === retries) throw error;
      await new Promise(resolve => setTimeout(resolve, 2000));
    }
  }
}

async function analyzeAsync(payload, onProgress) {
  const { task_id } = await postWithRetry("/api/analyze-async", payload);
  // 短轮询：每个请求都很短，从根本上规避代理读取超时与长连接被断开
  while (true) {
    await new Promise(resolve => setTimeout(resolve, 1500));
    const task = await pollTaskWithRetry(task_id);
    if (task.progress) onProgress(task.progress);
    if (task.status === "done") return task.report;
    if (task.status === "error") {
      const error = new Error(task.error || "分析失败");
      error.retryable = false;
      throw error;
    }
  }
}

function hideError() { $("errorBox").hidden = true; }
function showError(error) {
  $("errorBox").textContent = error.message || String(error);
  $("errorBox").hidden = false;
}

async function runAnalysis(task, htmlMode = false) {
  hideError();
  setLoading(true, htmlMode);
  try {
    const report = await task();
    state.report = report;
    state.productIndex = report.products.findIndex(item => item.matches.length);
    if (state.productIndex < 0) state.productIndex = 0;
    state.matchIndex = 0;
    state.variantIndex = null;
    renderReport();
    $("report").scrollIntoView({ behavior: "smooth", block: "start" });
  } catch (error) { showError(error); }
  finally { setLoading(false); }
}

$("urlTab").addEventListener("click", () => switchTab("url"));
$("htmlTab").addEventListener("click", () => switchTab("html"));
$("urlForm").addEventListener("submit", event => {
  event.preventDefault();
  const url = $("competitorUrl").value.trim();
  if (!url) return showError(new Error("请输入竞品网址"));
  runAnalysis(() => analyzeAsync(
    { url, max_pages: Number($("maxPages").value), full_site: Number($("maxPages").value) > 12 },
    updateProgress
  ));
});
$("htmlForm").addEventListener("submit", event => {
  event.preventDefault();
  const html = $("competitorHtml").value.trim();
  if (!html) return showError(new Error("请粘贴产品网页 HTML"));
  runAnalysis(() => api("/api/analyze-html", {
    method: "POST", headers: {"Content-Type": "application/json"},
    body: JSON.stringify({ html, url: $("sourceUrl").value.trim() })
  }), true);
});
$("demoButton").addEventListener("click", () => runAnalysis(() => api("/api/demo")));
$("newAnalysisButton").addEventListener("click", () => {
  state.report = null;
  $("report").hidden = true;
  $("methodSection").hidden = false;
  $("competitorUrl").value = "";
  $("competitorHtml").value = "";
  hideError();
  window.scrollTo({ top: 0, behavior: "smooth" });
});

function formatDate(value) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString("zh-CN", { hour12: false });
}

function renderReport() {
  const report = state.report;
  $("report").hidden = false;
  $("methodSection").hidden = true;
  $("demoNotice").hidden = report.mode !== "demo";
  const source = safeUrl(report.source_url);
  $("reportMeta").innerHTML = `来源：${source ? `<a class="source-link" href="${escapeHtml(source)}" target="_blank" rel="noopener">${escapeHtml(report.source_url)}</a>` : escapeHtml(report.source_url)} · ${escapeHtml(formatDate(report.created_at))} · 读取 ${report.pages_fetched} 页`;
  const categories = unique(report.products.map(item => item.competitor.category_name));
  const advantages = report.products.reduce((sum, item) => sum + (item.matches[0]?.comparison.advantages.length || 0), 0);
  const matched = report.products.filter(item => item.matches.length).length;
  const statData = [
    [report.products.length, "识别到竞品产品", `${matched} 个已匹配 KCD`],
    [matched, "完成同类匹配", `目录共 ${report.catalogue.series} 个系列`],
    [advantages, "首选匹配量化优势", "仅统计双方均有数据的项目"],
    [report.pages_fetched, "已读取网页", `${categories.length} 个产品品类`],
  ];
  $("stats").innerHTML = statData.map(([value, label, note]) => `<div class="stat-card"><small>${escapeHtml(label)}</small><strong>${value}</strong><span>${escapeHtml(note)}</span></div>`).join("");
  $("warnings").innerHTML = report.warnings.map(item => `<div class="warning-item">${escapeHtml(item)}</div>`).join("");
  $("strategyReview").innerHTML = strategyMarkup(report.catalogue.strategy);
  $("productSearch").value = "";
  $("orientationFilter").value = "";
  $("structureFilter").value = "";
  $("installationFilter").value = "";
  $("opticalFilter").value = "";
  renderProductList();
  renderDetail();
  renderPrintAppendix();
}

function renderProductList() {
  if (!state.report) return;
  const query = $("productSearch").value.trim().toLowerCase();
  const orientation = $("orientationFilter").value;
  const structure = $("structureFilter").value;
  const installation = $("installationFilter").value;
  const optical = $("opticalFilter").value;
  const items = state.report.products.map((item, index) => ({ item, index })).filter(({ item }) => {
    const text = `${item.competitor.name} ${item.competitor.model} ${item.competitor.category_name}`.toLowerCase();
    const itemOrientation = ["solar-street", "street-light"].includes(item.competitor.category) ? "不按横竖版分类" : (item.competitor.orientation || item.matches[0]?.appearance?.orientation_competitor || "未识别");
    const itemStructure = item.competitor.solar_structure || "unknown";
    const installations = item.competitor.installation || [];
    return text.includes(query) && (!orientation || itemOrientation === orientation) && (!structure || itemStructure === structure) && (!installation || (installation === "unknown" ? !installations.length : installations.includes(installation))) && (!optical || (optical === "unknown" ? !item.competitor.optical_type : item.competitor.optical_type === optical));
  });
  $("productCount").textContent = `${items.length} / ${state.report.products.length}`;
  if (!items.length) {
    $("productList").innerHTML = '<div class="empty-list">没有符合搜索条件的产品</div>';
    return;
  }
  $("productList").innerHTML = items.map(({ item, index }) => {
    const match = item.matches[0];
    const advantages = match?.comparison.advantages.length || 0;
    return `<button type="button" class="product-item ${index === state.productIndex ? "active" : ""}" data-product="${index}">
      <strong>${escapeHtml(item.competitor.name)}</strong>
      <small>${escapeHtml(item.competitor.category_name)}${item.competitor.model && item.competitor.model !== item.competitor.name ? ` · ${escapeHtml(item.competitor.model)}` : ""} · ${escapeHtml(item.competitor.orientation || item.matches[0]?.appearance?.orientation_competitor || "版式未识别")}${["solar-flood", "solar-street"].includes(item.competitor.category) ? ` · ${escapeHtml(item.competitor.structure_name)}` : ""}${item.competitor.optical_name ? ` · ${escapeHtml(item.competitor.optical_name)}` : ""}</small>
      <span class="mini-badge">${match ? `${escapeHtml(match.series.id)} · ${match.requires_review ? "参考·待确认" : `${advantages} 项 KCD 优势`}` : (["integrated", "split"].includes(item.competitor.solar_structure) ? "无同结构候选" : (item.competitor.orientation ? "无同版式候选" : "待人工确认品类"))}</span>
    </button>`;
  }).join("");
  document.querySelectorAll("[data-product]").forEach(button => button.addEventListener("click", () => {
    state.productIndex = Number(button.dataset.product);
    state.matchIndex = 0;
    state.variantIndex = null;
    renderProductList();
    renderDetail();
  }));
}

$("productSearch").addEventListener("input", renderProductList);
$("orientationFilter").addEventListener("change", renderProductList);
$("structureFilter").addEventListener("change", renderProductList);
$("installationFilter").addEventListener("change", renderProductList);
$("opticalFilter").addEventListener("change", renderProductList);

function verdictLabel(verdict) {
  return ({ kcd: "KCD 优势", competitor: "竞品优势", same: "基本相同", different: "参数差异", unknown: "待确认" })[verdict] || "待确认";
}

function appearanceMarkup(appearance) {
  if (!appearance) return '<div class="no-advantage">未进行外观图像分析，当前仅按品类和参数匹配。</div>';
  if (appearance.status !== "ok") return `<div class="no-advantage">${escapeHtml(appearance.summary)}</div>`;
  const colors = (appearance.colors_competitor || []).map(color => `<span class="color-swatch" style="background:${escapeHtml(color)}" title="竞品主色 ${escapeHtml(color)}"></span>`).join("");
  const kcdColors = (appearance.colors_kcd || []).map(color => `<span class="color-swatch" style="background:${escapeHtml(color)}" title="KCD 主色 ${escapeHtml(color)}"></span>`).join("");
  return `<div class="appearance-card"><div class="appearance-score"><strong>${appearance.score}</strong><span>/ 100<br>图像特征分（未校准）</span></div><div class="appearance-content"><div class="appearance-bar"><span style="width:${Math.max(0, Math.min(100, appearance.score))}%"></span></div><p>${escapeHtml(appearance.summary)}</p><div class="orientation-pill ${appearance.orientation_match ? "same" : "different"}">${appearance.orientation_match === null ? "路灯不区分横竖版" : `${appearance.orientation_match ? "同版式" : "跨版式"}：竞品 ${escapeHtml(appearance.orientation_competitor)} ↔ KCD ${escapeHtml(appearance.orientation_kcd)} · ${escapeHtml(appearance.orientation_source || "图像估计")}`}</div><div class="appearance-colors"><span>竞品 ${colors}</span><span>KCD ${kcdColors}</span><small>未校准，不是准确率；仅辅助候选匹配</small></div></div></div>`;
}

function sourceWarnings(competitor) {
  return (competitor.data_warnings || []).map(warning => `<div class="warning-item"><strong>源数据提醒：</strong>${escapeHtml(warning)}</div>`).join("");
}

function advantageCards(items, competitor = false) {
  if (!items.length) return "";
  return items.map(item => `<div class="advantage-card ${competitor ? "competitor" : ""}">
    <small>${competitor ? "竞品标称更高" : "KCD 标称更高"} · ${escapeHtml(item.label)}</small>
    <div class="advantage-values"><strong>${escapeHtml(competitor ? item.competitor_display : item.own_display)}</strong><span>vs ${escapeHtml(competitor ? item.own_display : item.competitor_display)}</span></div>
    <p>${escapeHtml(item.note)}</p>
  </div>`).join("");
}

function metricTable(metrics) {
  return `<div class="table-card"><table class="compare-table"><thead><tr><th>对比参数</th><th>KCD</th><th>竞品网页</th><th>结论与依据</th></tr></thead><tbody>
    ${metrics.map(item => `<tr><td>${escapeHtml(item.label)}</td><td>${escapeHtml(item.own_display)}</td><td>${escapeHtml(item.competitor_display)}</td><td><span class="verdict verdict-${escapeHtml(item.verdict)}">${verdictLabel(item.verdict)}</span><span class="metric-note">${escapeHtml(item.note)}</span></td></tr>`).join("")}
  </tbody></table></div>`;
}

function rawDetails(item, match) {
  const ownRows = Object.entries(match.variant.raw).map(([key, value]) => `<div class="raw-spec"><span>${escapeHtml(key)}</span><strong>${escapeHtml(value)}</strong></div>`).join("");
  const compLabels = { power_w: "功率", lumen_lm: "光通量", efficacy_lm_w: "光效", battery_v: "电池电压", battery_ah: "电池容量", solar_panel_w: "太阳能板", ip: "防护等级" };
  const compRows = Object.entries(compLabels).map(([key, label]) => {
    const value = unique(item.competitor.specs[key]);
    return `<div class="raw-spec"><span>${escapeHtml(label)}</span><strong>${escapeHtml(value.length ? value.join(" / ") : "未披露")}</strong></div>`;
  }).join("");
  return `<details class="raw-details"><summary>查看提取到的原始规格值</summary><div class="raw-specs">${ownRows}${compRows}</div></details>`;
}

function knowledgeMarkup(match) {
  const knowledge = match.series.knowledge || {};
  const selling = knowledge.selling_points || [];
  const meeting = knowledge.meeting_notes || [];
  const handwritten = knowledge.handwritten_notes || [];
  if (!knowledge.family && !selling.length && !meeting.length && !handwritten.length && !knowledge.status) return "";
  const points = [
    ...selling.map(point => `<li>${escapeHtml(point)}</li>`),
    ...meeting.map(point => `<li><strong>会议：</strong>${escapeHtml(point)}</li>`),
    ...handwritten.map(point => `<li><strong>手写补充：</strong>${escapeHtml(point)}</li>`)
  ];
  return `<div class="info-card knowledge-card"><h4>产品体系与热销定位</h4><div class="feature-tags">${knowledge.family ? `<span>${escapeHtml(knowledge.family)}</span>` : ""}${(knowledge.positioning || []).map(item => `<span>${escapeHtml(item)}</span>`).join("")}${knowledge.status ? `<span class="status-warning">${escapeHtml(knowledge.status)}</span>` : ""}</div>${points.length ? `<ul>${points.join("")}</ul>` : ""}<small class="knowledge-source">依据：${escapeHtml((knowledge.sources || []).join("、") || "产品目录")}${handwritten.length ? "；手写配置可能因版本不同而变化，不覆盖目录参数" : ""}</small></div>`;
}

function strategyMarkup(strategy) {
  if (!strategy) return "";
  const categoryNotes = Object.values(strategy.category_notes || {}).flat();
  const cautions = [...strategy.configuration_cautions, ...categoryNotes, ...(strategy.handwritten_note ? [strategy.handwritten_note] : [])];
  return `<details class="strategy-review"><summary>销售复核清单（会议总结与手写补充）</summary><div class="strategy-grid"><div><h4>重点对比维度</h4><ul>${strategy.comparison_focus.map(item => `<li>${escapeHtml(item)}</li>`).join("")}</ul></div><div><h4>客户确认问题与配置限制</h4><ul>${[...strategy.customer_questions, ...cautions].map(item => `<li>${escapeHtml(item)}</li>`).join("")}</ul></div></div></details>`;
}

function correctionMarkup(item) {
  const competitor = item.competitor;
  const categories = [["solar-flood","太阳能投光灯"],["solar-street","太阳能路灯"],["flood-light","市电投光灯"],["street-light","市电路灯"],["high-bay","工矿灯 / 高棚灯"],["garden-light","庭院灯"],["work-light","便携工作灯"],["other-lighting","其他照明"]];
  return `<details class="correction-box no-print"><summary>数据纠错并训练</summary><form data-correction><div class="correction-grid"><label>产品品类<select name="category">${categories.map(([value,label]) => `<option value="${value}" ${value === competitor.category ? "selected" : ""}>${label}</option>`).join("")}</select></label><label>太阳能结构<select name="solar_structure"><option value="" ${!competitor.solar_structure ? "selected" : ""}>结构待确认</option><option value="integrated" ${competitor.solar_structure === "integrated" ? "selected" : ""}>一体式</option><option value="split" ${competitor.solar_structure === "split" ? "selected" : ""}>分体式</option><option value="not-solar" ${competitor.solar_structure === "not-solar" ? "selected" : ""}>非太阳能</option></select></label><label>外观版式<select name="orientation"><option value="" ${!competitor.orientation ? "selected" : ""}>按图像估计</option><option value="横版" ${competitor.orientation === "横版" ? "selected" : ""}>横版</option><option value="竖版" ${competitor.orientation === "竖版" ? "selected" : ""}>竖版</option><option value="方版" ${competitor.orientation === "方版" ? "selected" : ""}>方版</option></select></label><label>光学结构<select name="optical_type"><option value="" ${!competitor.optical_type ? "selected" : ""}>待确认</option><option value="glass" ${competitor.optical_type === "glass" ? "selected" : ""}>玻璃</option><option value="lens" ${competitor.optical_type === "lens" ? "selected" : ""}>透镜</option><option value="hybrid" ${competitor.optical_type === "hybrid" ? "selected" : ""}>玻璃+透镜</option><option value="optional" ${competitor.optical_type === "optional" ? "selected" : ""}>玻璃/透镜可选</option></select></label><label>安装结构<select name="mount_style"><option value="" ${!competitor.mount_style ? "selected" : ""}>普通/待确认</option><option value="yoke" ${competitor.mount_style === "yoke" ? "selected" : ""}>U型支架/转接结构</option></select></label><label>安装方式（如灯杆、转接柄、支架）<input name="installation" value="${escapeHtml((competitor.installation_names || []).join(", "))}" placeholder="灯杆, 转接柄"></label><label>型号<input name="model" value="${escapeHtml(competitor.model)}"></label><label>功率 W（多个用逗号）<input name="power" value="${escapeHtml(unique(competitor.specs.power_w).join(", "))}"></label><label>光通量 lm（多个用逗号）<input name="lumens" value="${escapeHtml(unique(competitor.specs.lumen_lm).join(", "))}"></label><label>光效 lm/W<input name="efficacy" value="${escapeHtml(unique(competitor.specs.efficacy_lm_w).join(", "))}"></label><label>功率因数<input name="pf" value="${escapeHtml(unique(competitor.specs.power_factor).join(", "))}"></label><label>浪涌 kV<input name="surge" value="${escapeHtml(unique(competitor.specs.surge_kv).join(", "))}"></label><label>太阳能板 W<input name="panel" value="${escapeHtml(unique(competitor.specs.solar_panel_w).join(", "))}"></label><label>电池电压 V<input name="battery_v" value="${escapeHtml(unique(competitor.specs.battery_v).join(", "))}"></label><label>电池容量 Ah<input name="battery_ah" value="${escapeHtml(unique(competitor.specs.battery_ah).join(", "))}"></label></div><div class="correction-actions"><button class="secondary-button" type="submit">保存样本并重新训练</button><span data-feedback-status>纠错仅保存在本机，重新分析后生效。</span></div></form></details>`;
}

function structureMatchMarkup(item, match) {
  const competitor = item.competitor;
  const ownStructure = match.series.solar_structure ? ({integrated:"一体式",split:"分体式", "not-solar":"非太阳能"}[match.series.solar_structure] || "结构待确认") : "结构待确认";
  const installationLabels = {adapter:"转接柄/转接头", "straight-arm":"直柄/直臂", pole:"灯杆", bracket:"支架", wall:"壁装", pendant:"吊装", portable:"便携", surface:"吸顶", ground:"地插"};
  const ownInstallation = (match.series.installation || []).map(key => installationLabels[key]).filter(Boolean).join("、") || "待确认";
  const orientation = ["solar-street", "street-light"].includes(match.series.category) ? "不区分横竖版" : (match.appearance?.orientation_kcd ? `${match.appearance.orientation_competitor} ↔ ${match.appearance.orientation_kcd}` : "待识别");
  const competitorInstallation = (competitor.installation_names || []).join("、") + (competitor.mount_style === "yoke" ? "（U型支架）" : "");
  const ownInstallationDetail = ownInstallation + (match.series.knowledge?.mount_style === "yoke" ? "（U型支架）" : "");
  const ownOptical = ({glass:"玻璃", lens:"透镜", hybrid:"玻璃+透镜", optional:"玻璃/透镜可选"}[match.series.optical_type] || "光学待确认");
  const competitorBeam = competitor.beam_angle ? `${competitor.beam_angle}°` : "待确认";
  const ownBeam = match.series.beam_angle ? `${match.series.beam_angle}°` : "待确认";
  const competitorDepth = `${competitor.surface_form || "灯珠面待确认"} / ${competitor.depth_class || "厚度待确认"}`;
  const ownDepth = `${match.variant.surface_form || "灯珠面待确认"} / ${match.variant.depth_class || "厚度待确认"}`;
  return `<div class="structure-match"><div><small>太阳能结构</small><strong>${escapeHtml(competitor.structure_name)} ↔ ${escapeHtml(ownStructure)}</strong></div><div><small>安装方式</small><strong>${escapeHtml(competitorInstallation || "待确认")} ↔ ${escapeHtml(ownInstallationDetail)}</strong></div><div><small>外观版式</small><strong>${escapeHtml(orientation)}</strong></div><div><small>光学结构</small><strong>${escapeHtml(competitor.optical_name || "待确认")} ↔ ${escapeHtml(ownOptical)}</strong></div><div><small>光束角</small><strong>${escapeHtml(competitorBeam)} ↔ ${escapeHtml(ownBeam)}</strong></div><div><small>灯珠面 / 壳体</small><strong>${escapeHtml(competitorDepth)} ↔ ${escapeHtml(ownDepth)}</strong></div></div>`;
}

function activeMatch(item, matchIndex) {
  const match = item.matches[matchIndex] || item.matches[0];
  if (state.variantIndex === null || !match.variant_options?.length) return match;
  const option = match.variant_options[state.variantIndex] || match.variant_options[0];
  return { ...match, variant: option.variant, comparison: option.comparison };
}

function evidenceMarkup(match) {
  if (!match.evidence) return "";
  const labels = {category:"品类/版式", structure:"太阳能结构", orientation:"版式依据", optical:"光学结构", installation:"安装方式", parameters:"参数", appearance:"外观"};
  return `<details class="raw-details evidence-details"><summary>匹配证据与置信说明</summary><p>${match.review_reasons?.length ? `待确认项：${escapeHtml(match.review_reasons.join("、"))}。` : "关键结构均已确认。"} 外观分数仅用于排序，不是准确率。</p><div class="raw-specs">${Object.entries(match.evidence).map(([key, value]) => `<div class="raw-spec"><span>${labels[key] || key}</span><strong>${escapeHtml(value)}</strong></div>`).join("")}</div></details>`;
}

function comparisonMarkup(item, matchIndex = 0, printable = false) {
  const competitor = item.competitor;
  if (!item.matches.length) {
    const structureNote = ["solar-flood", "solar-street"].includes(competitor.category) && !competitor.solar_structure ? "太阳能一体式/分体式结构待确认，请先在“数据纠错并训练”中指定，再进行推荐。" : (["integrated", "split"].includes(competitor.solar_structure) ? `竞品为${escapeHtml(competitor.structure_name)}，暂无同结构 KCD 候选。` : "");
    const orientationNote = structureNote || (competitor.orientation && !["solar-street", "street-light"].includes(competitor.category) ? `官网版式为${escapeHtml(competitor.orientation)}，暂无同版式 KCD 候选。` : "未能确定对应 KCD 品类，请人工确认后再选择产品。");
    return `<div class="empty-state"><div class="unmatched-product">${imageMarkup(competitor.image, competitor.name)}<div><small>竞品产品</small><h3>${escapeHtml(competitor.model || competitor.name)}</h3><p>${escapeHtml(competitor.name)}</p></div></div><strong>${escapeHtml(competitor.name)}</strong>${sourceWarnings(competitor)}${orientationNote}</div>${correctionMarkup(item)}`;
  }
  const match = activeMatch(item, matchIndex);
  const comparison = match.comparison;
  const source = safeUrl(competitor.source_url);
  const variantOptions = match.variant_options?.length ? `<label class="variant-select">规格档位<select data-variant>${match.variant_options.map((option, index) => `<option value="${index}" ${option.variant.model === match.variant.model ? "selected" : ""}>${escapeHtml(option.variant.model)}</option>`).join("")}</select></label>` : "";
  const candidates = printable ? "" : `<div class="candidate-area"><div class="candidate-label">KCD 候选匹配（点击切换）</div><div class="candidate-tabs">
    ${item.matches.map((candidate, index) => `<button type="button" class="candidate-tab ${index === matchIndex ? "active" : ""}" data-match="${index}"><strong>${escapeHtml(candidate.series.id)} · ${escapeHtml(candidate.variant.model)}</strong><small>${escapeHtml(candidate.series.knowledge?.status || candidate.confidence)} · ${candidate.score} 分${candidate.appearance?.orientation_kcd && !["solar-street", "street-light"].includes(candidate.series.category) ? ` · ${escapeHtml(candidate.appearance.orientation_kcd)}` : ""}</small></button>`).join("")}
  </div>${variantOptions}<div class="match-reasons">${match.reasons.map(reason => `<span>${escapeHtml(reason)}</span>`).join("")}</div>${structureMatchMarkup(item, match)}</div>`;
  const advantages = comparison.advantages.length ? `<div class="advantage-grid">${advantageCards(comparison.advantages)}</div>` : `<div class="no-advantage">当前双方公开参数中，没有可核实的 KCD 量化优势。请查看下方参数差异与待确认项。</div>`;
  const competitorAdvantages = comparison.competitor_advantages.length ? `<div class="section-title"><h3>竞品标称优势</h3><span>用于销售风险预判</span></div><div class="advantage-grid">${advantageCards(comparison.competitor_advantages, true)}</div>` : "";
  const gaps = comparison.information_gaps.length ? comparison.information_gaps.map(gap => `<li>${escapeHtml(gap)}</li>`).join("") : "<li>双方已提取到的可比参数见上表，无额外信息缺口。</li>";
  return `<article class="print-product">
    <div class="detail-card">
      <div class="detail-top">
        <div class="detail-kicker"><span class="category-badge">${escapeHtml(competitor.category_name)}</span>${source ? `<a class="source-link" href="${escapeHtml(source)}" target="_blank" rel="noopener">查看竞品来源 ↗</a>` : ""}</div>
        ${sourceWarnings(competitor)}
        <div class="product-pair">
          <div class="product-panel">${imageMarkup(competitor.image, competitor.name)}<div><small>竞品产品</small><h3>${escapeHtml(competitor.model || competitor.name)}</h3><p>${escapeHtml(competitor.name)}</p></div></div>
          <div class="versus">VS</div>
          <div class="product-panel">${imageMarkup(match.series.image, match.series.title, true)}<div><small>${match.requires_review ? "KCD 参考型号（待确认）" : "KCD 推荐型号"}</small><h3>${escapeHtml(match.series.id)} · ${escapeHtml(match.variant.model)}</h3><p>${escapeHtml(match.series.category_name)}</p></div></div>
        </div>
      </div>
      ${candidates}${printable ? structureMatchMarkup(item, match) : ""}
      <div class="summary-box"><strong>${escapeHtml(comparison.summary)}</strong><p>匹配依据：${escapeHtml(match.reasons.join("；"))}${comparison.competitor_benchmark ? `<br>同档对比：竞品 ${escapeHtml(comparison.competitor_benchmark)} ↔ KCD ${escapeHtml(match.variant.model)}` : ""}</p></div>
    </div>
    ${evidenceMarkup(match)}
    <div class="section-title"><h3>外观对比</h3><span>轮廓、构图与主色调的图像估计</span></div>
    ${appearanceMarkup(match.appearance)}
    <div class="section-title"><h3>KCD 量化优势</h3><span>仅基于双方已披露的同单位参数</span></div>
    ${advantages}${competitorAdvantages}
    <div class="section-title"><h3>逐项参数对照</h3><span>未披露 ≠ 不具备</span></div>
    ${metricTable(comparison.metrics)}
    <p class="energy-note">${escapeHtml(comparison.structure_note)}</p>
    <p class="energy-note">${escapeHtml(comparison.energy_note)}</p>
    <div class="section-title"><h3>销售跟进要点</h3><span>产品特点不直接等同于竞争优势</span></div>
    <div class="info-grid">
      <div class="info-card"><h4>需要竞品进一步确认</h4><ul>${gaps}<li>${escapeHtml(comparison.ip_note)}</li></ul></div>
      <div class="info-card"><h4>KCD 产品特点（非强弱判定）</h4><div class="feature-tags">${comparison.kcd_features.map(feature => `<span>${escapeHtml(feature)}</span>`).join("")}</div></div>
      ${knowledgeMarkup(match)}
    </div>
    ${printable ? "" : rawDetails(item, match)}
    ${printable ? "" : correctionMarkup(item)}
    <p class="caveat">${escapeHtml(comparison.caveat)}</p>
  </article>`;
}

function renderDetail() {
  if (!state.report) return;
  const item = state.report.products[state.productIndex];
  if (!item) {
    $("comparisonDetail").innerHTML = '<div class="empty-state"><strong>暂未识别到可对比产品</strong>请尝试输入具体产品页，或改用“粘贴 HTML”模式。</div>';
    return;
  }
  $("comparisonDetail").innerHTML = comparisonMarkup(item, state.matchIndex);
  document.querySelectorAll("[data-match]").forEach(button => button.addEventListener("click", () => {
    state.matchIndex = Number(button.dataset.match);
    state.variantIndex = null;
    renderDetail();
  }));
  document.querySelector("[data-variant]")?.addEventListener("change", event => {
    state.variantIndex = Number(event.target.value);
    renderDetail();
  });
}

function renderPrintAppendix() {
  if (!state.report) return;
  $("printAppendix").innerHTML = state.report.products.map(item => comparisonMarkup(item, 0, true)).join("");
}

function reportBaseName() {
  if (!state.report) return "KCD-竞品对比";
  let host = "report";
  try { host = new URL(state.report.source_url).hostname.replace(/^www\./, ""); } catch {}
  return `KCD-竞品对比-${host}-${new Date().toISOString().slice(0, 10)}`.replace(/[\\/:*?"<>|]/g, "-");
}

function download(content, type, extension) {
  const blob = new Blob([content], { type });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = reportBaseName() + extension;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

$("csvButton").addEventListener("click", () => {
  if (!state.report) return;
  const rows = [["竞品产品", "竞品品类", "KCD 系列", "KCD 规格", "匹配理由", "参数", "KCD 值", "竞品值", "结论", "说明", "外观相似度", "外观分析", "竞品来源"]];
  state.report.products.forEach(item => {
    const match = item.matches[0];
    if (!match) {
      rows.push([item.competitor.name, item.competitor.category_name, "待人工匹配", "", "", "", "", "", "待确认", "", "", "", item.competitor.source_url]);
      return;
    }
    match.comparison.metrics.forEach(metric => rows.push([
      item.competitor.name, item.competitor.category_name, match.series.id, match.variant.model, match.reasons.join("；"), metric.label, metric.own_display, metric.competitor_display, verdictLabel(metric.verdict), metric.note, match.appearance?.score ?? "未分析", match.appearance?.summary || "", item.competitor.source_url
    ]));
  });
  const csv = "﻿" + rows.map(row => row.map(value => `"${String(value ?? "").replace(/"/g, '""')}"`).join(",")).join("\r\n");
  download(csv, "text/csv;charset=utf-8", ".csv");
});

function blobToDataUrl(blob) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = reject;
    reader.readAsDataURL(blob);
  });
}

async function embeddedReportImages() {
  const kcdSources = state.report.products.flatMap(item => item.matches.map(match => "/" + match.series.image));
  const competitorSources = state.report.products.filter(item => item.matches.length).map(item => item.competitor.image).filter(Boolean).map(source => "/api/image?url=" + encodeURIComponent(safeUrl(source)));
  const sources = unique([...kcdSources, ...competitorSources]);
  const entries = await Promise.all(sources.map(async source => {
    const response = await fetch(source);
    if (!response.ok) throw new Error(`无法打包产品图：${source}`);
    return [source, await blobToDataUrl(await response.blob())];
  }));
  return Object.fromEntries(entries);
}

$("htmlButton").addEventListener("click", async () => {
  if (!state.report) return;
  $("htmlButton").disabled = true;
  $("htmlButton").textContent = "正在打包…";
  try {
  const styles = `body{font-family:Segoe UI,Microsoft YaHei,Arial,sans-serif;color:#12242d;max-width:1200px;margin:30px auto;padding:0 24px;line-height:1.55;font-size:13px}h1{font-size:28px}h2{font-size:20px;margin-top:32px;border-bottom:2px solid #e67c1b;padding-bottom:8px}h3{font-size:15px;margin-top:22px}.meta,.caveat,.metric-note{color:#687981;font-size:11px}.warning{background:#fff7e7;padding:12px;margin:12px 0}.pair{display:grid;grid-template-columns:1fr 1fr;gap:20px}.panel{border:1px solid #dfe6e8;border-radius:8px;padding:15px}.panel img{max-width:110px;max-height:110px;object-fit:contain;float:left;margin-right:14px}.summary{background:#fff1e3;padding:14px;border-radius:7px;margin:12px 0}table{border-collapse:collapse;width:100%;margin:12px 0}th,td{border:1px solid #dfe6e8;padding:8px;text-align:left;vertical-align:top}th{background:#f3f6f6}.kcd{color:#b8560b;font-weight:700}.competitor{color:#8a6326;font-weight:700}.unknown{color:#687981}.reasons{font-size:11px;color:#687981}.page{page-break-before:always}.page:first-of-type{page-break-before:auto}@media print{body{max-width:none;margin:0;font-size:10px}.page{page-break-before:always}}@media(max-width:650px){.pair{grid-template-columns:1fr}}`;
  const pages = state.report.products.map(item => {
    const match = item.matches[0];
    if (!match) return `<section class="page"><h2>${escapeHtml(item.competitor.name)}</h2>${sourceWarnings(item.competitor)}<p>暂无 KCD 同类产品，需人工匹配。</p></section>`;
    const c = match.comparison;
    return `<section class="page"><h2>${escapeHtml(item.competitor.name)} × KCD ${escapeHtml(match.variant.model)}</h2>
      <div class="reasons">${escapeHtml(item.competitor.category_name)} · ${escapeHtml(match.reasons.join("；"))}</div>
      ${structureMatchMarkup(item, match)}
      ${sourceWarnings(item.competitor)}
      <div class="summary">${escapeHtml(c.summary)}</div>
      ${knowledgeMarkup(match)}
      <h3>外观对比</h3><p>${escapeHtml(match.appearance?.summary || "未进行外观图像分析，当前仅按品类和参数匹配。")}</p>
      <div class="pair"><div class="panel"><h3>竞品</h3>${imageMarkup(item.competitor.image, item.competitor.name)}<p>${escapeHtml(item.competitor.name)}</p><p class="meta">${escapeHtml(item.competitor.source_url)}</p></div><div class="panel"><h3>KCD</h3>${imageMarkup(match.series.image, match.series.title, true)}<p>${escapeHtml(match.series.title)}</p><p>${escapeHtml(match.variant.model)}</p></div></div>
      <h3>逐项参数对照</h3><table><thead><tr><th>参数</th><th>KCD</th><th>竞品</th><th>结论</th><th>依据</th></tr></thead><tbody>${c.metrics.map(metric => `<tr><td>${escapeHtml(metric.label)}</td><td>${escapeHtml(metric.own_display)}</td><td>${escapeHtml(metric.competitor_display)}</td><td class="${escapeHtml(metric.verdict)}">${verdictLabel(metric.verdict)}</td><td>${escapeHtml(metric.note)}</td></tr>`).join("")}</tbody></table><p class="meta">${escapeHtml(c.energy_note)}</p>
      <h3>待确认事项</h3><ul>${c.information_gaps.map(gap => `<li>${escapeHtml(gap)}</li>`).join("")}<li>${escapeHtml(c.ip_note)}</li></ul><p class="caveat">${escapeHtml(c.caveat)}</p></section>`;
  }).join("");
  let html = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>${escapeHtml(reportBaseName())}</title><style>${styles}</style></head><body><h1>KCD 同行竞品对比报告</h1><p class="meta">来源：${escapeHtml(state.report.source_url)}<br>生成时间：${escapeHtml(formatDate(state.report.created_at))} · KCD 数据：${escapeHtml(state.report.catalogue.source)}</p>${state.report.mode === "demo" ? '<div class="warning"><strong>虚构示例：</strong>不代表任何真实厂家或产品。</div>' : ""}${state.report.warnings.map(warning => `<div class="warning">${escapeHtml(warning)}</div>`).join("")}${strategyMarkup(state.report.catalogue.strategy)}${pages}</body></html>`;
  const images = await embeddedReportImages();
  Object.entries(images).forEach(([source, dataUrl]) => {
    html = html.split(`src="${escapeHtml(source)}"`).join(`src="${dataUrl}"`);
  });
  download(html, "text/html;charset=utf-8", ".html");
  } catch (error) { showError(error); }
  finally {
    $("htmlButton").disabled = false;
    $("htmlButton").textContent = "导出报告";
  }
});
$("printButton").addEventListener("click", () => window.print());

document.addEventListener("submit", async event => {
  if (!event.target.matches("[data-correction]")) return;
  event.preventDefault();
  const form = event.target;
  const item = state.report?.products[state.productIndex];
  if (!item) return;
  const values = name => form.elements[name].value.split(/[,，、/\s]+/).filter(Boolean).map(Number).filter(Number.isFinite);
  const installationMap = {"灯杆":"pole", "转接柄":"adapter", "转接头":"adapter", "直柄":"straight-arm", "直臂":"straight-arm", "支架":"bracket", "壁装":"wall", "吊装":"pendant", "悬挂":"pendant", "便携":"portable", "手持":"portable", "吸顶":"surface", "地插":"ground", "地埋":"ground"};
  const installation = form.elements.installation.value.split(/[,，、/]+/).map(value => value.trim()).filter(Boolean).map(value => installationMap[value] || value).filter(value => Object.values(installationMap).includes(value));
  const status = form.querySelector("[data-feedback-status]");
  const button = form.querySelector("button[type=submit]");
  button.disabled = true;
  status.textContent = "正在保存样本并重新训练…";
  try {
    const result = await api("/api/feedback", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({
      name: item.competitor.name, source_url: item.competitor.source_url, category: form.elements.category.value,
      solar_structure: form.elements.solar_structure.value, installation, mount_style: form.elements.mount_style.value, orientation: form.elements.orientation.value, optical_type: form.elements.optical_type.value,
      model: form.elements.model.value.trim(), power_w: values("power"), lumen_lm: values("lumens"),
      efficacy_lm_w: values("efficacy"), power_factor: values("pf"), surge_kv: values("surge"),
      solar_panel_w: values("panel"), battery_v: values("battery_v"), battery_ah: values("battery_ah")
    })});
    status.textContent = `已保存并训练 ${result.samples} 条样本（含 ${result.feedback} 条纠错）。请点击“开始分析”重新生成报告。`;
  } catch (error) { status.textContent = error.message; }
  finally { button.disabled = false; }
});

api("/api/health").then(data => { $("catalogueCount").textContent = `${data.series} 系列 · ${data.variants} 规格`; }).catch(() => {});
