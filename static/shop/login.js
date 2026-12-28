(() => {
  const button = document.querySelector(".secret-field button");
  const password = document.querySelector(".secret-field input");
  button.hidden = false;
  button.addEventListener("click", () => {
    const show = password.type === "password";
    password.type = show ? "text" : "password";
    button.setAttribute("aria-pressed", String(show));
    password.focus();
  });
})();
