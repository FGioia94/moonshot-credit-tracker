# moonshot-credit-tracker
tool to track credits on moonshot shop.

## Revenue calculator

The React calculator supports:

- Per-asset purchases, with revenue split among that asset's credited artists.
- A **One of each asset revenue** scenario, where a net revenue pool is split using every
  artist's combined credit across the complete asset library.
- PDF exports for both calculation types.

In the one-of-each scenario, enter the net revenue already available for artist distribution.
The calculator counts each library asset once, sums all artist credits across those assets,
and allocates the revenue by each artist's share of the total library credit.

## Credit manager

A separate local tool to create and edit `ui/calculator/public/assets_data.json`, the file the
calculator reads. It needs only Python. Start it with `credit_manager.bat` or
`python manager/server.py`, and it opens at `http://localhost:5180`.

First time: open **Kitsu**, log in with your normal Kitsu account, choose the productions, and press
**Check Kitsu**. You see every change before it is applied. A remembered login is encrypted for your
Windows user in `manager/login.json`, which is not committed. `manager/.env` is optional: it can hold
the Kitsu address, or a service account or bot token.

- Each department becomes one entry per asset (`Cat_Textures`), with everyone assigned at zero. The
  **Kitsu** page shows which task type goes to which entry, and you can change it there.
- The Pipeline department is skipped. You can switch any task type on or off in the **Kitsu** page.
- Use a Kitsu account that can see every task (manager or higher), otherwise some people are missing.
- A **global credit** gives a person a fixed credit on every task of a department from a date on.
- Values typed by hand, in the tool or directly in the file, are never overwritten.
- **Credit report** shows the calculator above on the current local credits. It needs Node.js the first
  time, to build it.
- With the automatic update on, new tasks, assets and assignments arrive while the tool is open.
- The tool only reads from Kitsu.

`manager/state.json` holds the global credits and the Kitsu links: commit it with the JSON. Every
write first saves both files in `backups/auto/` (last 50). To go back, stop the tool and restore
both files from the same backup. The online calculator changes only when you push to `main`.

Tests: `python -m unittest discover manager`

## Deploy on GitHub Pages

This repo is configured to deploy the React UI in `ui/calculator` automatically through GitHub Actions.

### 1) Push to GitHub

From the repository root:

```powershell
git add .
git commit -m "Setup GitHub Pages deployment"
git push origin main
```

### 2) Enable Pages (first time only)

In your GitHub repository:

- Go to **Settings** → **Pages**.
- Under **Build and deployment**, set **Source** to **GitHub Actions**.

### 3) Open your deployed app

After the workflow finishes, your app URL will be:

`https://<your-github-username>.github.io/moonshot-credit-tracker/`

You can also see the exact URL in the workflow run output
