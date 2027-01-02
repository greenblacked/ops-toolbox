/* rpt-table-filter: a live row filter above long tables.

   Any Markdown table (table:not([class]) inside .md-typeset) with at least
   MIN_ROWS body rows gets a labelled search box above it. Typing narrows the
   rows: a row stays when every whitespace-separated term of the query is a
   substring of its text, case-insensitively, so "linux doctor" or "dry run"
   work. In a table with a Task or Platform column, a "task:report" or
   "platform:linux" term must instead equal that column's cell. Rows are
   only given the hidden attribute, never removed, so the browser's find,
   copy and print still see them (print shows every row).

   A ?filter=terms query parameter pre-fills the box, so another page can
   link to a filtered view. A link to the current page with that parameter
   filters in place and adds a history entry; so does a link to the page
   without it while the address has one, which shows every row again. Back
   and forward restore the filter. Such a click is handled before Material's
   instant navigation, which does not reload a page when only the query
   changes. The query text comes from the address bar, so it is treated as
   untrusted: the DOM is built with createElement and textContent only, and
   typing never changes the address.

   ES5 on purpose (old iOS Safari and Android WebViews): no let/const, arrow
   functions or URLSearchParams; Element.closest is feature-detected. No
   network, no storage. Without JavaScript the table is unchanged.

   The pure functions are exported for the unit tests in
   test-env/python/tests/test_docs_site.py; in a browser the file installs
   itself instead. */
(function (root, factory) {
  "use strict";
  var api = factory();
  if (typeof module === "object" && module && module.exports) {
    module.exports = api;
  } else if (root && root.document) {
    api.install(root);
  }
}(typeof window !== "undefined" ? window : this, function () {
  "use strict";

  var MIN_ROWS = 15;
  var MAX_QUERY = 100;
  /* Column headers a "name:value" term can address. */
  var FIELDS = ["task", "platform"];

  /* Lowercase, with every run of whitespace collapsed to one space. */
  function normalize(text) {
    return String(text == null ? "" : text).toLowerCase().replace(/\s+/g, " ").replace(/^ | $/g, "");
  }

  function terms(query) {
    var parts = normalize(query).split(" ");
    var out = [];
    for (var i = 0; i < parts.length; i++) {
      if (parts[i]) {
        out.push(parts[i]);
      }
    }
    return out;
  }

  /* True when every term of the query occurs in the row text. An empty
     query matches every row. cells optionally maps a column name to that
     cell's normalized text; a "name:value" term for such a column must equal
     it. */
  function matches(rowText, query, cells) {
    var wanted = terms(query);
    var hay = normalize(rowText);
    for (var i = 0; i < wanted.length; i++) {
      var colon = wanted[i].indexOf(":");
      var name = wanted[i].slice(0, colon > 0 ? colon : 0);
      if (cells && Object.prototype.hasOwnProperty.call(cells, name)) {
        if (cells[name] !== wanted[i].slice(colon + 1)) {
          return false;
        }
      } else if (hay.indexOf(wanted[i]) === -1) {
        return false;
      }
    }
    return true;
  }

  /* The status line. Empty while no filter is applied, so the live region
     says nothing until the reader types. */
  function countLabel(shown, total, query) {
    var q = normalize(query);
    if (!q) {
      return "";
    }
    if (shown === 0) {
      return "No rows match \"" + q + "\"";
    }
    return "Showing " + shown + " of " + total + (total === 1 ? " row" : " rows");
  }

  /* The filter parameter of a location.search string ("?filter=dry+run"),
     decoded, at most MAX_QUERY characters; "" when absent. A malformed
     percent escape keeps the raw text rather than throwing. */
  function readQuery(search) {
    var text = String(search == null ? "" : search).replace(/^\?/, "");
    if (!text) {
      return "";
    }
    var pairs = text.split("&");
    for (var i = 0; i < pairs.length; i++) {
      var eq = pairs[i].indexOf("=");
      var name = eq === -1 ? pairs[i] : pairs[i].slice(0, eq);
      if (name !== "filter") {
        continue;
      }
      var value = eq === -1 ? "" : pairs[i].slice(eq + 1).replace(/\+/g, " ");
      try {
        value = decodeURIComponent(value);
      } catch (e) {
        /* keep the raw text */
      }
      return value.slice(0, MAX_QUERY);
    }
    return "";
  }

  function closest(el, selector) {
    if (typeof el.closest === "function") {
      return el.closest(selector);
    }
    var match = el.matches || el.msMatchesSelector || el.webkitMatchesSelector;
    for (var node = el; node && node.nodeType === 1; node = node.parentNode) {
      if (match && match.call(node, selector)) {
        return node;
      }
    }
    return null;
  }

  function install(win) {
    var doc = win.document;
    if (!doc || typeof doc.querySelectorAll !== "function") {
      return;
    }
    var counter = 0;
    /* The page last scanned and the filter its address held. */
    var page = "";
    var urlQuery = "";

    function enhance(table, initial) {
      if (table.getAttribute("data-rpt-filter") !== null) {
        return;
      }
      var body = table.tBodies && table.tBodies[0];
      if (!body || body.rows.length < MIN_ROWS) {
        return;
      }
      table.setAttribute("data-rpt-filter", "");
      /* Material wraps each table in a scrolling container; the box goes
         before that container, or before the table if it is not wrapped. */
      var anchor = closest(table, ".md-typeset__scrollwrap") || table;
      if (!anchor.parentNode) {
        return;
      }
      counter += 1;
      var id = "rpt-filter-" + counter;

      var box = doc.createElement("div");
      box.className = "rpt-filter";
      var label = doc.createElement("label");
      label.setAttribute("for", id);
      label.textContent = "Filter rows";
      var input = doc.createElement("input");
      input.type = "search";
      input.id = id;
      input.setAttribute("autocomplete", "off");
      input.setAttribute("spellcheck", "false");
      var status = doc.createElement("p");
      status.className = "rpt-filter__count";
      status.setAttribute("role", "status");
      status.setAttribute("aria-live", "polite");
      box.appendChild(label);
      box.appendChild(input);
      box.appendChild(status);
      anchor.parentNode.insertBefore(box, anchor);

      var rows = body.rows;
      var head = table.tHead && table.tHead.rows[0];
      var texts = [];
      var cells = [];
      for (var i = 0; i < rows.length; i++) {
        texts.push(normalize(rows[i].textContent));
        var named = {};
        for (var c = 0; head && c < head.cells.length; c++) {
          var name = normalize(head.cells[c].textContent);
          if (FIELDS.indexOf(name) !== -1 && rows[i].cells[c]) {
            named[name] = normalize(rows[i].cells[c].textContent);
          }
        }
        cells.push(named);
      }

      function apply() {
        var shown = 0;
        for (var j = 0; j < rows.length; j++) {
          var keep = matches(texts[j], input.value, cells[j]);
          rows[j].hidden = !keep;
          if (keep) {
            shown += 1;
          }
        }
        status.textContent = countLabel(shown, rows.length, input.value);
      }

      input.addEventListener("input", apply);
      input.addEventListener("keydown", function (event) {
        var key = event.key || "";
        if ((key === "Escape" || key === "Esc") && input.value) {
          input.value = "";
          apply();
          event.preventDefault();
        }
      });
      table.rptSetFilter = function (query) {
        input.value = query;
        apply();
      };
      if (initial) {
        table.rptSetFilter(initial);
      }
    }

    function filterTables(query) {
      var tables = doc.querySelectorAll("table[data-rpt-filter]");
      for (var i = 0; i < tables.length; i++) {
        if (tables[i].rptSetFilter) {
          tables[i].rptSetFilter(query);
        }
      }
    }

    /* Material closes the drawer and the search when it follows a link; a
       click kept from it has to do the same. */
    function closeOverlays() {
      var ids = ["__drawer", "__search"];
      for (var i = 0; i < ids.length; i++) {
        var toggle = doc.getElementById(ids[i]);
        if (toggle && toggle.checked) {
          toggle.click();
        }
      }
    }

    /* A click, or Enter, on a link to the page being read, when that link or
       the current address carries a filter. */
    function onClick(event) {
      var target = event.target;
      if (event.defaultPrevented || !target || target.nodeType !== 1) {
        return;
      }
      var link = closest(target, "a[href]");
      var here = win.location;
      if (!link || link.protocol !== here.protocol || link.host !== here.host ||
          link.pathname !== here.pathname || link.hash ||
          !(readQuery(link.search) || readQuery(here.search)) ||
          !doc.querySelector("table[data-rpt-filter]")) {
        return;
      }
      /* Material listens on the body and would take over the click. Stopping
         it here leaves modified clicks to the browser. */
      event.stopPropagation();
      if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey ||
          event.altKey || link.target || !win.history || !win.history.pushState) {
        return;
      }
      event.preventDefault();
      if (link.search === here.search) {
        win.history.replaceState(win.history.state, "", link.href);
      } else {
        win.history.pushState(null, "", link.href);
      }
      urlQuery = readQuery(link.search);
      filterTables(urlQuery);
      closeOverlays();
      /* Following the page's own link goes to the top, as navigation does. */
      if (!urlQuery) {
        win.scrollTo(0, 0);
      }
    }

    /* Back and forward. Only a changed filter is applied, so moving between
       anchors keeps what the reader typed. */
    function onPopState() {
      if (win.location.pathname !== page) {
        return;
      }
      var query = readQuery(win.location.search);
      if (query !== urlQuery) {
        urlQuery = query;
        filterTables(query);
      }
    }

    function scan() {
      var initial = readQuery(win.location ? win.location.search : "");
      page = win.location ? win.location.pathname : "";
      urlQuery = initial;
      var tables = doc.querySelectorAll(".md-typeset table:not([class])");
      for (var i = 0; i < tables.length; i++) {
        enhance(tables[i], initial);
      }
    }

    if (win.location && typeof doc.addEventListener === "function" &&
        typeof win.addEventListener === "function") {
      doc.addEventListener("click", onClick, true);
      win.addEventListener("popstate", onPopState);
    }

    /* Material's document$ emits on the first load and after every instant
       navigation; without it, run once when the page is ready. */
    if (win.document$ && typeof win.document$.subscribe === "function") {
      win.document$.subscribe(scan);
    } else if (doc.readyState === "loading") {
      doc.addEventListener("DOMContentLoaded", scan);
    } else {
      scan();
    }
  }

  return {
    MIN_ROWS: MIN_ROWS,
    normalize: normalize,
    matches: matches,
    countLabel: countLabel,
    readQuery: readQuery,
    install: install
  };
}));
