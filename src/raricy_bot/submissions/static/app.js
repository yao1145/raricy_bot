/* Logos 投稿页脚本：无外部依赖，所有用户数据一律通过 textContent / DOM API 渲染。 */
(function () {
  "use strict";

  var CATEGORIES = ["治愈", "搞笑", "扎心", "励志", "哲思"];
  var ORIGIN_LABELS = { original: "自创", repost: "转载" };
  var VISIBILITY_LABELS = { link: "凭链接可读", internal: "仅 core+", public: "公开" };

  var state = {
    me: null,
    tab: "compose",
    inputMode: "paste",
    selectedFile: null,
    category: CATEGORIES[0],
    page: 1,
    perPage: 20,
    total: 0,
    loadingMine: false,
    submitting: false
  };

  function $(id) {
    return document.getElementById(id);
  }

  function clearChildren(node) {
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function makeEl(tag, className, text) {
    var el = document.createElement(tag);
    if (className) {
      el.className = className;
    }
    if (text !== undefined && text !== null) {
      el.textContent = String(text);
    }
    return el;
  }

  // --- 主题切换 --------------------------------------------------------------

  function applyTheme(theme) {
    var root = document.documentElement;
    root.classList.add("theme-instant-swap");
    if (theme === "light" || theme === "dark") {
      root.setAttribute("data-theme", theme);
    } else {
      root.removeAttribute("data-theme");
    }
    syncThemeIcon();
    window.getComputedStyle(root).getPropertyValue("color");
    window.requestAnimationFrame(function () {
      window.requestAnimationFrame(function () {
        root.classList.remove("theme-instant-swap");
      });
    });
  }

  function effectiveDark() {
    var explicit = document.documentElement.getAttribute("data-theme");
    if (explicit === "dark") {
      return true;
    }
    if (explicit === "light") {
      return false;
    }
    return window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
  }

  function syncThemeIcon() {
    var dark = effectiveDark();
    $("icon-moon").hidden = dark;
    $("icon-sun").hidden = !dark;
  }

  function initTheme() {
    var saved = null;
    try {
      saved = window.localStorage.getItem("logos-theme");
    } catch (e) {
      saved = null;
    }
    applyTheme(saved || "");
    $("theme-btn").addEventListener("click", function () {
      var next = effectiveDark() ? "light" : "dark";
      applyTheme(next);
      try {
        window.localStorage.setItem("logos-theme", next);
      } catch (e) {
        // localStorage 不可用时仅本次生效
      }
    });
    if (window.matchMedia) {
      window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", syncThemeIcon);
    }
  }

  // --- Toast -----------------------------------------------------------------

  function showToast(text, kind) {
    var root = $("toast-root");
    while (root.children.length >= 3) {
      root.removeChild(root.firstChild);
    }
    var item = makeEl("div", "toast toast-" + (kind || "info"));
    if (String(text).length > 22) {
      item.classList.add("toast-wrap");
    }
    item.setAttribute("role", "status");
    var span = makeEl("span", "toast-text", text);
    var closeBtn = makeEl("button", "btn-icon", "×");
    closeBtn.type = "button";
    closeBtn.setAttribute("aria-label", "关闭提示");

    var timerId = null;
    var remaining = 5200;
    var startedAt = 0;

    function dismiss() {
      if (timerId !== null) {
        window.clearTimeout(timerId);
        timerId = null;
      }
      if (item.parentNode) {
        item.parentNode.removeChild(item);
      }
    }

    function schedule() {
      startedAt = Date.now();
      timerId = window.setTimeout(dismiss, remaining);
    }

    item.addEventListener("mouseenter", function () {
      if (timerId !== null) {
        window.clearTimeout(timerId);
        timerId = null;
        remaining = Math.max(600, remaining - (Date.now() - startedAt));
      }
    });
    item.addEventListener("mouseleave", function () {
      if (timerId === null) {
        schedule();
      }
    });
    closeBtn.addEventListener("click", dismiss);

    item.appendChild(span);
    item.appendChild(closeBtn);
    root.appendChild(item);
    schedule();
  }

  // --- 视图切换与输入模式 ----------------------------------------------------

  function switchTab(tab) {
    state.tab = tab === "mine" ? "mine" : "compose";
    var isCompose = state.tab === "compose";
    $("panel-compose").hidden = !isCompose;
    $("panel-mine").hidden = isCompose;

    var tc = $("tab-compose");
    var tm = $("tab-mine");
    tc.classList.toggle("is-active", isCompose);
    tc.setAttribute("aria-selected", isCompose ? "true" : "false");
    tm.classList.toggle("is-active", !isCompose);
    tm.setAttribute("aria-selected", isCompose ? "false" : "true");

    if (!isCompose) {
      loadMine(state.page);
    }
  }

  function switchInputMode(mode) {
    state.inputMode = mode === "file" ? "file" : "paste";
    var isPaste = state.inputMode === "paste";
    $("paste-panel").hidden = !isPaste;
    $("file-panel").hidden = isPaste;

    var pt = $("input-paste-tab");
    var ft = $("input-file-tab");
    pt.classList.toggle("is-active", isPaste);
    pt.setAttribute("aria-pressed", isPaste ? "true" : "false");
    ft.classList.toggle("is-active", !isPaste);
    ft.setAttribute("aria-pressed", isPaste ? "false" : "true");
  }

  // --- 文件选择 -------------------------------------------------------------

  var ALLOWED_EXTS = [".md", ".docx", ".doc", ".txt"];

  function extAllowed(name) {
    var lower = String(name || "").toLowerCase();
    return ALLOWED_EXTS.some(function (ext) {
      return lower.slice(-ext.length) === ext;
    });
  }

  function setSelectedFile(file) {
    var alertBox = $("form-alert");
    if (!file) {
      state.selectedFile = null;
      $("file-input").value = "";
      $("filepick").hidden = true;
      return;
    }
    if (!extAllowed(file.name)) {
      alertBox.textContent = "仅支持 .md、.docx、.doc、.txt 格式的文件";
      alertBox.hidden = false;
      showToast("仅支持 .md、.docx、.doc、.txt 格式的文件", "danger");
      return;
    }
    alertBox.hidden = true;
    state.selectedFile = file;
    $("file-name").textContent = file.name;
    $("filepick").hidden = false;
  }

  function initFilePicker() {
    var dz = $("dropzone");
    var input = $("file-input");

    function openDialog() {
      input.click();
    }

    dz.addEventListener("click", openDialog);
    dz.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter" || ev.key === " ") {
        ev.preventDefault();
        openDialog();
      }
    });
    input.addEventListener("change", function () {
      if (input.files && input.files.length > 0) {
        setSelectedFile(input.files[0]);
      }
    });
    $("file-clear").addEventListener("click", function (ev) {
      ev.stopPropagation();
      setSelectedFile(null);
    });

    dz.addEventListener("dragover", function (ev) {
      ev.preventDefault();
      dz.classList.add("is-dragover");
    });
    dz.addEventListener("dragleave", function () {
      dz.classList.remove("is-dragover");
    });
    dz.addEventListener("drop", function (ev) {
      ev.preventDefault();
      dz.classList.remove("is-dragover");
      if (ev.dataTransfer && ev.dataTransfer.files && ev.dataTransfer.files.length > 0) {
        setSelectedFile(ev.dataTransfer.files[0]);
      }
    });
  }

  // --- 类别同壳下拉 ----------------------------------------------------------

  var dropdownHighlight = 0;

  function buildCategoryOptions() {
    var menu = $("category-menu");
    clearChildren(menu);
    CATEGORIES.forEach(function (name, idx) {
      var opt = makeEl("div", "dropdown-option", null);
      opt.id = "cat-opt-" + idx;
      opt.setAttribute("role", "option");
      opt.setAttribute("data-value", name);
      opt.tabIndex = -1;
      var dot = makeEl("span", "cat-dot dot-" + idx);
      dot.setAttribute("aria-hidden", "true");
      opt.appendChild(dot);
      opt.appendChild(makeEl("span", null, name));

      opt.addEventListener("click", function () {
        selectCategory(name);
        closeCategoryMenu(true);
      });
      menu.appendChild(opt);
    });
    refreshCategoryOptions(0);
  }

  function refreshCategoryOptions(highlightIdx) {
    dropdownHighlight = highlightIdx;
    var options = $("category-menu").querySelectorAll(".dropdown-option");
    for (var i = 0; i < options.length; i += 1) {
      var selected = options[i].getAttribute("data-value") === state.category;
      options[i].setAttribute("aria-selected", selected ? "true" : "false");
      options[i].classList.toggle("is-highlight", i === highlightIdx);
    }
  }

  function selectCategory(name) {
    if (CATEGORIES.indexOf(name) === -1) {
      return;
    }
    state.category = name;
    $("category-value").textContent = name;
    refreshCategoryOptions(CATEGORIES.indexOf(name));
  }

  function isCategoryOpen() {
    return $("category-trigger").getAttribute("aria-expanded") === "true";
  }

  function openCategoryMenu() {
    var dropdown = $("category-dropdown");
    var menu = $("category-menu");
    var trigger = $("category-trigger");
    var rect = trigger.getBoundingClientRect();
    var spaceBelow = window.innerHeight - rect.bottom;
    dropdown.classList.toggle("is-up", spaceBelow < 240 && rect.top > spaceBelow);
    menu.hidden = false;
    trigger.setAttribute("aria-expanded", "true");
    var idx = Math.max(0, CATEGORIES.indexOf(state.category));
    refreshCategoryOptions(idx);
    trigger.setAttribute("aria-activedescendant", "cat-opt-" + idx);
  }

  function closeCategoryMenu(focusTrigger) {
    var menu = $("category-menu");
    var trigger = $("category-trigger");
    menu.hidden = true;
    trigger.setAttribute("aria-expanded", "false");
    trigger.removeAttribute("aria-activedescendant");
    if (focusTrigger) {
      trigger.focus();
    }
  }

  function initCategoryDropdown() {
    buildCategoryOptions();
    var trigger = $("category-trigger");
    var dropdown = $("category-dropdown");

    trigger.addEventListener("click", function () {
      if (isCategoryOpen()) {
        closeCategoryMenu(false);
      } else {
        openCategoryMenu();
      }
    });

    trigger.addEventListener("keydown", function (ev) {
      if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
        ev.preventDefault();
        if (!isCategoryOpen()) {
          openCategoryMenu();
        } else {
          var next = (dropdownHighlight + (ev.key === "ArrowDown" ? 1 : -1) + CATEGORIES.length) % CATEGORIES.length;
          refreshCategoryOptions(next);
          trigger.setAttribute("aria-activedescendant", "cat-opt-" + next);
        }
      } else if (ev.key === "Enter" || ev.key === " ") {
        if (isCategoryOpen()) {
          ev.preventDefault();
          selectCategory(CATEGORIES[dropdownHighlight]);
          closeCategoryMenu(false);
        }
      } else if (ev.key === "Escape") {
        if (isCategoryOpen()) {
          ev.preventDefault();
          closeCategoryMenu(false);
        }
      } else if (ev.key === "Tab") {
        closeCategoryMenu(false);
      }
    });

    document.addEventListener("click", function (ev) {
      if (!dropdown.contains(ev.target) && isCategoryOpen()) {
        closeCategoryMenu(false);
      }
    });
  }

  // --- 数据加载与渲染 --------------------------------------------------------

  function updateQuotaPill() {
    if (!state.me) {
      return;
    }
    $("quota-pill").textContent = "今日已投 " + state.me.today_used + " / " + state.me.daily_limit + " 篇";
  }

  async function loadMe() {
    var res = await fetch("/api/me", { credentials: "same-origin" });
    if (res.status === 401) {
      window.location.assign("/");
      return false;
    }
    var data = await res.json();
    if (!data || data.code !== 200) {
      return false;
    }
    state.me = data;
    $("user-name").textContent = data.username;
    $("user-box").hidden = false;
    updateQuotaPill();
    return true;
  }

  function categoryClass(name) {
    var idx = CATEGORIES.indexOf(name);
    return idx >= 0 ? "cat-pill-" + idx : "tag-gray";
  }

  function statusTone(status) {
    if (status === "published") {
      return "status-ok";
    }
    if (status === "queued" || status === "selected") {
      return "status-brand";
    }
    if (status === "unconfirmed" || status === "retry_wait") {
      return "status-warn";
    }
    return "status-bad";
  }

  function formatTime(ts) {
    try {
      return new Intl.DateTimeFormat("zh-CN", {
        timeZone: "Asia/Shanghai",
        year: "numeric",
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
        hour12: false
      }).format(new Date(ts * 1000));
    } catch (e) {
      return new Date(ts * 1000).toLocaleString();
    }
  }

  async function loadMine(page) {
    if (state.loadingMine) {
      return;
    }
    state.loadingMine = true;
    state.page = Math.max(1, page || 1);
    $("mine-loading").hidden = false;
    $("mine-empty").hidden = true;
    $("mine-pager").hidden = true;

    try {
      var res = await fetch("/api/my/submissions?page=" + state.page, { credentials: "same-origin" });
      if (res.status === 401) {
        window.location.assign("/");
        return;
      }
      var data = await res.json();
      var list = $("mine-list");
      clearChildren(list);

      var items = (data && data.items) || [];
      state.total = (data && data.total) || 0;
      $("mine-count").textContent = "共 " + state.total + " 篇";

      if (items.length === 0) {
        $("mine-empty").hidden = false;
      } else {
        items.forEach(function (item) {
          var card = makeEl("article", "card mine-card");
          card.appendChild(makeEl("h3", "mine-title", item.title));

          var tags = makeEl("div", "meta-row");
          tags.appendChild(makeEl("span", "tag-pill " + categoryClass(item.category), item.category));
          tags.appendChild(makeEl("span", "tag-pill tag-gray", ORIGIN_LABELS[item.origin_kind] || item.origin_kind));
          tags.appendChild(makeEl("span", "tag-pill tag-gray", item.anonymous ? "匿名" : "实名"));
          tags.appendChild(makeEl("span", "tag-pill tag-gray", VISIBILITY_LABELS[item.visibility] || item.visibility));
          tags.appendChild(makeEl("span", "tag-pill " + statusTone(item.status), item.status_label));
          card.appendChild(tags);

          if (item.status_hint) {
            card.appendChild(makeEl("p", "status-hint", item.status_hint));
          }

          var foot = makeEl("div", "mine-foot");
          foot.appendChild(makeEl("time", "meta-time", formatTime(item.created_at)));
          if (item.blog_url) {
            var link = makeEl("a", "btn btn-primary", "阅读文章");
            link.href = item.blog_url;
            link.target = "_blank";
            link.rel = "noopener noreferrer";
            foot.appendChild(link);
          }
          card.appendChild(foot);
          list.appendChild(card);
        });
      }

      var totalPages = Math.max(1, Math.ceil(state.total / state.perPage));
      $("page-info").textContent = state.page + " / " + totalPages;
      $("page-prev").disabled = state.page <= 1;
      $("page-next").disabled = state.page >= totalPages;
      $("mine-pager").hidden = state.total <= state.perPage;
    } catch (e) {
      showToast("加载我的投稿失败，请稍后重试", "danger");
    } finally {
      state.loadingMine = false;
      $("mine-loading").hidden = true;
    }
  }

  // --- 提交 -----------------------------------------------------------------

  function radioValue(name) {
    var nodes = document.getElementsByName(name);
    for (var i = 0; i < nodes.length; i += 1) {
      if (nodes[i].checked) {
        return nodes[i].value;
      }
    }
    return "";
  }

  function setSubmitting(flag) {
    state.submitting = flag;
    var btn = $("submit-btn");
    btn.disabled = flag;
    btn.setAttribute("aria-busy", flag ? "true" : "false");
    $("submit-spinner").hidden = !flag;
  }

  async function handleSubmit(ev) {
    ev.preventDefault();
    if (state.submitting) {
      return;
    }
    var alertBox = $("form-alert");
    alertBox.hidden = true;

    var title = $("title-input").value.trim();
    if (!title || title.length > 30) {
      var msg = title ? "标题不能超过 30 字" : "请填写标题";
      alertBox.textContent = msg;
      alertBox.hidden = false;
      showToast(msg, "danger");
      $("title-input").focus();
      return;
    }
    if (state.inputMode === "paste" && !$("content-input").value.trim()) {
      alertBox.textContent = "正文不能为空";
      alertBox.hidden = false;
      showToast("正文不能为空", "danger");
      $("content-input").focus();
      return;
    }
    if (state.inputMode === "file" && !state.selectedFile) {
      alertBox.textContent = "请选择要上传的文件";
      alertBox.hidden = false;
      showToast("请选择要上传的文件", "danger");
      $("dropzone").focus();
      return;
    }

    var fd = new FormData();
    fd.append("title", title);
    fd.append("input_mode", state.inputMode);
    fd.append("anonymous", radioValue("anonymous"));
    fd.append("origin_kind", radioValue("origin_kind"));
    fd.append("category", state.category);
    fd.append("visibility", radioValue("visibility"));
    if (state.inputMode === "paste") {
      fd.append("content", $("content-input").value);
    } else {
      fd.append("file", state.selectedFile);
    }

    setSubmitting(true);
    try {
      var res = await fetch("/api/submissions", {
        method: "POST",
        body: fd,
        credentials: "same-origin"
      });
      if (res.status === 401) {
        window.location.assign("/");
        return;
      }
      var data = null;
      try {
        data = await res.json();
      } catch (e) {
        data = null;
      }
      if (res.ok && data && data.code === 200) {
        $("content-input").value = "";
        setSelectedFile(null);
        $("title-input").value = "";
        $("title-count").textContent = "0 / 30";
        if (state.me) {
          state.me.today_used = Math.min(state.me.daily_limit, state.me.today_used + 1);
          updateQuotaPill();
        }
        showToast("投稿成功，已加入候选池", "success");
        switchTab("mine");
        loadMe().catch(function () {});
      } else {
        var errMsg = (data && data.message) ? data.message : "投稿失败，请稍后重试";
        alertBox.textContent = errMsg;
        alertBox.hidden = false;
        showToast(errMsg, "danger");
        if (errMsg.indexOf("标题") !== -1) {
          $("title-input").focus();
        }
      }
    } catch (e) {
      alertBox.textContent = "网络连接失败，本次投稿结果未确认，请先到「我的投稿」确认后再重试";
      alertBox.hidden = false;
      showToast("网络异常，请先查看「我的投稿」避免重复提交", "danger");
    } finally {
      setSubmitting(false);
    }
  }

  function initEvents() {
    $("tab-compose").addEventListener("click", function () {
      switchTab("compose");
    });
    $("tab-mine").addEventListener("click", function () {
      switchTab("mine");
    });
    $("input-paste-tab").addEventListener("click", function () {
      switchInputMode("paste");
    });
    $("input-file-tab").addEventListener("click", function () {
      switchInputMode("file");
    });
    $("title-input").addEventListener("input", function (ev) {
      $("title-count").textContent = ev.target.value.length + " / 30";
    });
    $("empty-go").addEventListener("click", function () {
      switchTab("compose");
    });
    $("page-prev").addEventListener("click", function () {
      if (state.page > 1) {
        loadMine(state.page - 1);
      }
    });
    $("page-next").addEventListener("click", function () {
      var totalPages = Math.max(1, Math.ceil(state.total / state.perPage));
      if (state.page < totalPages) {
        loadMine(state.page + 1);
      }
    });
    $("compose-form").addEventListener("submit", handleSubmit);
    $("logout-btn").addEventListener("click", async function () {
      try {
        await fetch("/auth/logout", { method: "POST", credentials: "same-origin" });
      } catch (e) {
        // 即使网络失败也回到首页刷新会话状态
      }
      window.location.assign("/");
    });
  }

  document.addEventListener("DOMContentLoaded", async function () {
    initTheme();
    initFilePicker();
    initCategoryDropdown();
    initEvents();
    try {
      await loadMe();
    } catch (e) {
      showToast("获取账号信息失败，请刷新重试", "danger");
    }
  });
})();
