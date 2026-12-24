// A playlist's screens (pages/admin/playlist.html): the rows in [data-screens] are what the form
// posts, in the order they show. A row is dragged, or moved with its up and down buttons, to a
// new place; Remove moves it to [data-spare], whose fields are disabled so the form leaves it
// out; Add screen moves the chosen spare row back to the end. Each row's [data-position] shows
// its place.
for (const editor of document.querySelectorAll("[data-playlist]")) {
  const list = editor.querySelector("[data-screens]");
  const spare = editor.querySelector("[data-spare]");
  const picker = editor.querySelector("select[name='add_screen']");
  const addButton = editor.querySelector("[data-add]");
  const empty = editor.querySelector("[data-screens-empty]");

  const renumber = () => {
    const rows = list.querySelectorAll("[data-screen]");
    rows.forEach((row, index) => {
      row.querySelector("[data-position]").textContent = String(index + 1);
    });
    if (empty) {
      empty.hidden = rows.length > 0;
    }
    const left = picker.querySelectorAll("option[value]:not([value=''])").length;
    picker.disabled = left === 0;
    addButton.disabled = left === 0;
  };

  const setEnabled = (row, enabled) => {
    row.querySelectorAll("input, button").forEach((field) => {
      field.disabled = !enabled;
    });
  };

  const offer = (row) => {
    const option = document.createElement("option");
    option.value = row.dataset.screen;
    option.textContent = row.dataset.label;
    picker.append(option);
  };

  editor.addEventListener("click", (event) => {
    const button = event.target.closest("button[data-remove], button[data-up], button[data-down]");
    if (!button) {
      return;
    }
    event.preventDefault();
    const row = button.closest("[data-screen]");
    if (button.hasAttribute("data-remove")) {
      setEnabled(row, false);
      spare.append(row);
      offer(row);
    } else if (button.hasAttribute("data-up") && row.previousElementSibling) {
      list.insertBefore(row, row.previousElementSibling);
    } else if (button.hasAttribute("data-down") && row.nextElementSibling) {
      list.insertBefore(row.nextElementSibling, row);
    }
    renumber();
  });

  addButton.addEventListener("click", (event) => {
    event.preventDefault();
    const id = picker.value;
    const row = id ? spare.querySelector(`[data-screen="${CSS.escape(id)}"]`) : null;
    if (!row) {
      return;
    }
    setEnabled(row, true);
    list.append(row);
    picker.querySelector(`option[value="${CSS.escape(id)}"]`).remove();
    picker.value = "";
    renumber();
  });

  let dragged = null;
  list.addEventListener("dragstart", (event) => {
    dragged = event.target.closest("[data-screen]");
    event.dataTransfer.effectAllowed = "move";
  });
  list.addEventListener("dragover", (event) => {
    const over = event.target.closest("[data-screen]");
    if (!dragged || !over || over === dragged) {
      return;
    }
    event.preventDefault();
    const box = over.getBoundingClientRect();
    const below = event.clientY > box.top + box.height / 2;
    list.insertBefore(dragged, below ? over.nextSibling : over);
  });
  list.addEventListener("drop", (event) => {
    event.preventDefault();
  });
  list.addEventListener("dragend", () => {
    dragged = null;
    renumber();
  });

  // An empty Shows box takes the default show time: it says which, as the admin types it
  // (playlist_view_service.show_default_label says the same on the server).
  const rotate = editor.querySelector("input[name='rotate_seconds']");
  if (rotate) {
    rotate.addEventListener("input", () => {
      const seconds = Number.parseInt(rotate.value, 10);
      const label = seconds > 0 ? `${seconds} s` : "until swiped";
      editor.querySelectorAll("input[name^='show_for_']").forEach((box) => {
        box.placeholder = label;
      });
    });
  }

  spare.querySelectorAll("[data-screen]").forEach((row) => setEnabled(row, false));
  renumber();
}
