# TruNego Quick Match

This local demo runs independently of the marketplace and does not change your accounts or data. It uses the existing project code in app/graph.py, app/agents, app/guardrails.py and app/llm.py. Tested with the engine from creativeoriginal25/trunego at 814d060.

## Start on Windows

1. Extract this ZIP into the existing TruNego project folder. The quickmatch folder, Start-TruNego.cmd, run_quickmatch.py and the original app folder must be siblings.
2. Double-click Start-TruNego.cmd, or run the following in PowerShell from that folder.

    .\.venv\Scripts\python.exe run_quickmatch.py

3. Open http://127.0.0.1:8011/ if the browser does not open. Ctrl+C in the terminal stops it. If using another OS run python run_quickmatch.py in the existing virtual environment. Dependencies are the original project's requirements.txt. No new keys are needed for offline use.

## 60-second demo

- Leave Many-to-many and the example selected. Click Negotiate for me. Three synthetic buyers and three synthetic sellers enter a single market. Inspect the matched cells and the alternatives. Each seller has one unit.
- Show why the cheapest shop is ineligible for your brief. Select You × Orbit, read the transcript and point out how the seller changes both the package and the price. Review the draft and print it to PDF. Each selected pair has a separate proposal.
- Select One-to-one and choose Byteworks. Rerun the same brief. The pre-check rejects the deadline/warranty mismatch. Edit the brief to say "Find a laptop under ₹45,000 with 1 year warranty within 10 days" and try again.
- The judge can change the amount, days or warranty years. The English parser uses patterns for a single laptop with one INR budget, delivery in days and warranty in years. It does not interpret arbitrary instructions. Under is strict. Unrecognized additional preferences may be ignored. Use sample data.
- Explain that mock mode uses actual rule-based agent decisions and generated messages from the project engine, with paced playback. It does not call Gemini. The live option is shown only when your existing provider settings resolve to a live provider at startup. Use the existing .env locally, with LLM_PROVIDER=gemini and a valid GEMINI_API_KEY and model. Restart after changes. Live requests can take longer, incur API charges and send private example data to the configured model providers, including fallback providers. For an initial live test choose One-to-one with Orbit. The original engine may switch providers or use rule-based fallback. Fallback turns are marked. Provider selected is not confirmation that every turn came from that provider.

## What the prototype measures

The server checks eligibility first. Compatible candidates run separate bilateral LangGraph negotiations, sequentially, up to six rounds each. A final check verifies price, warranty and delivery. The matching algorithm exhaustively searches allocations for this small market, maximizing the number of matches, minimizing total price, then minimizing total rounds. It makes no global fairness claim. Price balance is a coarse band from the engine's price-only fairness metric. The speed score is based on rounds, not seconds. Only structured deal terms govern the proposal.

This is a local, single-operator demonstration with seeded seller capabilities and two seeded additional buyers. It is not an authenticated multi-user market, an external merchant integration or a binding agreement. The operator can inspect all published conversations. The application omits private brief objects from responses, but negotiation behavior can imply limits. There is no persistence, signing, stock reservation across runs, external order or payment. The original TruWork workflow stays separate.

Run checks with python -m pytest -q quickmatch/test_demo.py.
