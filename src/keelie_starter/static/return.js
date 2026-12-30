// The page a person comes back to from a payment. Our server reads the subscription from Keelie every
// two seconds, for a minute at most.
(function () {
  "use strict";
  const { stateUrl, planUrl, card } = document.getElementById("return").dataset;
  const isCard = card !== undefined;
  const headline = document.getElementById("headline");
  const message = document.getElementById("message");
  const started = Date.now();
  async function check() {
    try {
      const answer = await fetch(stateUrl, { headers: { "Accept": "application/json" } });
      if (answer.ok) {
        const state = await answer.json();
        if (state.done) {
          headline.textContent = isCard ? "Your card is saved" : "Thank you";
          message.textContent = isCard
            ? "Nothing was charged."
            : "Your balance is " + state.balance + " credits." + (state.note ? " " + state.note : "");
          document.getElementById("next").style.display = "block";
          return;
        }
      }
    } catch (e) { /* the next check may work */ }
    if (Date.now() - started < 60000) {
      setTimeout(check, 2000);
      return;
    }
    headline.textContent = isCard ? "Your card is being saved" : "Your payment is being processed";
    const again = document.createElement("a");
    again.href = planUrl;
    again.textContent = "Check your plan again later";
    message.replaceChildren("It can take a little longer. ", again, ".");
  }
  check();
})();
