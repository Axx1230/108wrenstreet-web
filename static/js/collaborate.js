(() => {
  "use strict";

  // This module submits the collaboration form to Web3Forms, updates button
  // feedback, and restores the submit control after success or failure.
  const $ = window.WrenSite.$;

  $("#collaborate-form")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget;
    const submit = $("button[type=submit]", form);
    const feedback = $("#collaborate-feedback");
    const formData = new FormData(form);
    formData.append("access_key", "f7c63430-9a59-4f30-9b49-4f058b0aed60");
    const originalLabel = submit.innerHTML;

    feedback.textContent = "";
    feedback.classList.remove("is-error");
    submit.disabled = true;
    submit.textContent = "Sending...";
    try {
      const response = await fetch("https://api.web3forms.com/submit", {
        method: "POST",
        body: formData,
      });
      const data = await response.json();
      if (!response.ok || !data.success) {
        throw new Error(data.message || "Your message could not be sent. Please try again.");
      }

      form.reset();
      feedback.textContent = "Thanks for reaching out. Your message has been sent.";
    } catch (error) {
      feedback.textContent = error.message || "Something went wrong. Please try again.";
      feedback.classList.add("is-error");
    } finally {
      submit.disabled = false;
      submit.innerHTML = originalLabel;
    }
  });
})();
