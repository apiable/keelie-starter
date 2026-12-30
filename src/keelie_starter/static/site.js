// Every page's script. In a file, never inline, so a site can send a content security policy with
// `script-src 'self'`.
// A form that can't be undone asks first, with the words in its data-confirm. This runs before the
// listener below, so a "no" leaves the button on.
document.querySelectorAll("form[data-confirm]").forEach(function (form) {
  form.addEventListener("submit", function (event) {
    if (!window.confirm(form.dataset.confirm)) event.preventDefault();
  });
});
// One click, one request: a button disables itself when its form sends.
document.querySelectorAll("form[data-once]").forEach(function (form) {
  form.addEventListener("submit", function (event) {
    if (event.defaultPrevented) return;
    setTimeout(function () {
      form.querySelectorAll("button[type=submit]").forEach(function (b) { b.disabled = true; });
    }, 0);
  });
});
// A suggestion button fills a field with its value.
document.querySelectorAll("button[data-fill]").forEach(function (button) {
  button.addEventListener("click", function () {
    const field = document.getElementById(button.dataset.fill);
    if (field) { field.value = button.dataset.value; field.focus(); }
  });
});
// A copy button copies the text of the element its data-copy names.
document.querySelectorAll("button[data-copy]").forEach(function (button) {
  button.addEventListener("click", function () {
    const source = document.getElementById(button.dataset.copy);
    if (!source) return;
    navigator.clipboard.writeText(source.innerText.trim()).then(function () {
      const was = button.textContent;
      button.textContent = "Copied";
      setTimeout(function () { button.textContent = was; }, 1500);
    });
  });
});
