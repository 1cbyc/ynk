# Website deployment

Cloudflare Workers Builds connects `1cbyc/ynk` directly to the `ynk-site` Worker.
Pushing to `main` starts a production deployment to https://ynk.nsisong.com.

The Cloudflare build settings are:

- Production branch: `main`
- Root directory: `/`
- Build command: empty (the site is already static)
- Deploy command: `npx wrangler deploy`
- Watched paths: all files
- Preview builds: disabled

`wrangler.jsonc` defines the Worker name, the `site/` asset directory, and the
custom domain. Cloudflare manages the repository connection and deployment
credential in Workers & Pages > ynk-site > Settings > Builds.

Check the Worker's build history for the pushed commit and successful deployment.
Website deployments do not use GitHub Actions. The separate package publishing
workflow remains in `.github/workflows/publish.yml`.
