- `worker/package.json` overrides the `ws` that wrangler's `miniflare` pins,
  from 8.23.1 to 8.23.4, which fixes four high severity denial of service
  advisories (GHSA-rx28-c24h-x234, GHSA-w7p6-25gg-jppr, GHSA-8862-65x6-997w
  and GHSA-25qv-j4h4-x525). The command-line tool in wrangler 4.171.1 also
  has its own compiled-in copy of `ws` 8.23.1, which an override cannot
  change. The Worker uses no `ws`, so the site was not exposed.
