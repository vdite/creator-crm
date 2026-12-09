"use strict";

document.addEventListener("DOMContentLoaded", () => {
  // Rückfrage vor dem Löschen
  document.querySelectorAll("form[data-confirm]").forEach((form) => {
    form.addEventListener("submit", (event) => {
      if (!window.confirm(form.dataset.confirm)) event.preventDefault();
    });
  });

  // Rechnungsadresse kopieren (Clipboard-API braucht HTTPS/localhost, sonst Fallback)
  document.querySelectorAll("[data-copy]").forEach((button) => {
    button.addEventListener("click", async () => {
      const text = button.dataset.copy;
      let ok = false;
      try {
        await navigator.clipboard.writeText(text);
        ok = true;
      } catch {
        const area = document.createElement("textarea");
        area.value = text;
        area.style.position = "fixed";
        area.style.opacity = "0";
        document.body.appendChild(area);
        area.select();
        try { ok = document.execCommand("copy"); } catch { ok = false; }
        area.remove();
      }
      const label = button.textContent;
      button.textContent = ok ? (button.dataset.copied || "✓")
        : (button.dataset.copyFailed || label);
      setTimeout(() => { button.textContent = label; }, 1600);
    });
  });

  // Dateiauswahl: Text kommt aus der Seite, also in der Sprache der App statt der des Browsers
  document.querySelectorAll(".file-pick input[type=file]").forEach((input) => {
    const out = input.parentElement.querySelector(".file-names");
    input.addEventListener("change", () => {
      const files = Array.from(input.files || []);
      if (!files.length) out.textContent = input.dataset.none;
      else if (files.length === 1) out.textContent = files[0].name;
      else out.textContent = input.dataset.count.replace("{n}", String(files.length));
    });
  });

  // Läuft eine Recherche, Seite neu laden, sobald sie fertig ist
  const poller = document.querySelector("[data-poll]");
  if (poller) {
    let tries = 0;
    const tick = async () => {
      tries += 1;
      try {
        const response = await fetch(poller.dataset.poll, { headers: { Accept: "application/json" } });
        if (response.ok) {
          const data = await response.json();
          if (data.status !== "pending" && data.status !== "running") {
            // Ungespeicherte Eingaben nicht verwerfen
            const dirty = Array.from(document.querySelectorAll("form input, form textarea"))
              .some((el) => el.type !== "hidden" && el.value !== el.defaultValue);
            if (!dirty) window.location.reload();
            return;
          }
        }
      } catch { /* nächster Versuch */ }
      if (tries < 90) setTimeout(tick, 4000);
    };
    setTimeout(tick, 3000);
  }
});
