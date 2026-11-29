# AWS deployment (Phase 5): a public demo on one server

One EC2 server runs the frontend, the API, the worker and Postgres (with
pgvector); Neo4j is on Aura. The app is public at a CloudFront HTTPS link
(`https://<id>.cloudfront.net`). Anyone can run analyses within daily limits;
you, with the API key, have full access.

> **Change from the restart plan.** The plan said "only you can access the
> app" and that a public connection must fail. On 2026-11-28 the owner chose a
> public link where visitors may run analyses with limits. What still holds:
> the server itself accepts nothing from the internet except CloudFront, a
> direct connection to it fails, and admin access is Session Manager only.
> Setting `public_access = false` in `terraform.tfvars` restores the private
> setup (no inbound rules at all, Session Manager port forwarding).

```
visitor --HTTPS--> CloudFront --HTTP:80, X-Origin-Verify--> server: frontend --/api--> API --> Postgres, Neo4j Aura, LLM APIs
you (admin)  --Session Manager--> server shell (no SSH, no open admin port)
```

## How the public link is protected

| Risk | Protection |
|---|---|
| Someone bypasses CloudFront (and its HTTPS) | The server's only inbound rule is port 80 from CloudFront's published address range. The API also refuses any request without the secret `X-Origin-Verify` header that only your distribution adds (`/health` excepted). |
| Strangers spend your AI budget | Each visitor IP may start 5 analyses per 24 hours, and all visitors together 50 (Terraform variables `public_daily_limit_per_ip`, `public_daily_limit_total`). The visitor IP comes from CloudFront's `CloudFront-Viewer-Address`, so a fresh browser does not reset it. 50 a day is about $0.20 a day of AI calls at most. Also set monthly spend limits in the Anthropic, OpenAI and Cohere consoles as a backstop. |
| Visitors see each other's logs | History shows only your own incidents (an anonymous ID kept in your browser) plus incidents the owner featured. An incident's link is unguessable; anyone with it can view it, only its submitter can vote on it. Visitors and IPs are stored only as keyed hashes. The form asks people not to paste secrets. |
| Plain HTTP | CloudFront redirects HTTP to HTTPS and adds standard security headers. |

You use the same public link: click **Owner sign-in** in the header and paste
your API key. Owner requests have no limits, see every incident and can
**feature** an incident so every visitor sees it in their history (a good way
to show finished sample analyses).

## Costs (estimate; check it in the AWS Pricing Calculator)

Running 24/7 in us-east-1, on-demand list prices as of writing:

| Item | Per month |
|---|---|
| t3.small (2 GB; the stack uses about 440 MB at rest, plus 2 GB swap) | about $15.20 |
| 20 GB encrypted gp3 disk | about $1.60 |
| Elastic IP (public IPv4, billed hourly) | about $3.65 |
| CloudFront (free tier: 1 TB and 10 million requests a month) | $0 |
| ECR images, S3 backups and bundles, logs | about $0.50 |
| **Total AWS** | **about $21**: $100 of credits lasts about 4.5 months |
| AI calls (Anthropic, OpenAI, Cohere; not covered by AWS credits) | about $0.004 per analysis; capped near $6 a month by the default limits |

The budget (`budget_limit_usd`, default $25) measures usage **before**
credits, so its emails show the real burn rate. Check your credits' expiry and
eligible services in Billing > Credits. Stopping the server
(`scripts/aws/stop.ps1`) stops the compute charge but takes the link offline.

## One-time setup

### 1. Your machine
Install the [AWS CLI v2](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html)
and [Terraform](https://developer.hashicorp.com/terraform/install) (1.6 or
newer). The [Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html)
is needed only for `connect.ps1` (port forwarding) and interactive shells.

### 2. Your AWS account
1. Turn on MFA for the root user, and do not use it day to day.
2. In Billing and Cost Management, check whether the account is on the Free plan
   or the Paid plan, and how many credits are left and until when. A Free plan
   account closes when its credits run out or six months after it was opened,
   whichever comes first; upgrading to the Paid plan keeps it open, and the
   remaining credits still apply.
3. Create an IAM user for yourself with console access and MFA, in a group with
   `AdministratorAccess` and `SignInLocalDevelopmentAccess`. Do **not** use IAM
   Identity Center or AWS Organizations on a Free plan account: joining an
   organization upgrades the account to the Paid plan and ends its Free Tier
   credits.
4. Sign in from the terminal with short-lived credentials (AWS CLI 2.32 or
   newer): `aws login --profile rootcause` (it opens the browser), then
   `$env:AWS_PROFILE = 'rootcause'`. A session lasts up to 12 hours;
   `aws logout --profile rootcause` ends it. Never create access keys, and never
   paste credentials into chat or into files you commit.

### 3. Keys and Neo4j
- Claude Console: a separate key named **rca-agent-aws**, with a spend limit.
- OpenAI and Cohere (production key): set monthly spend limits.
- A free **Neo4j Aura** instance (URI, user, password). Optional: without it the
  analyses have no dependency graph.

### 4. Create the infrastructure
```powershell
cd infra\terraform
copy terraform.tfvars.example terraform.tfvars   # set budget_alert_email (gitignored)
terraform init
terraform plan -out rootcause.tfplan   # read what will be created (first run: 39 to add)
terraform apply rootcause.tfplan       # does exactly that saved plan
terraform output public_url
```
This creates the network, the server and its Elastic IP, the CloudFront
distribution, IAM roles, two ECR repositories, the backup bucket, the budget,
the GitHub OIDC role, and the public-mode settings in Parameter Store
(including the CloudFront origin secret, generated by Terraform; it is the one
secret in the local Terraform state). A new CloudFront distribution takes a
few minutes to deploy.

### 5. Secrets
```powershell
.\scripts\aws\set-secrets.ps1
```
Enter the rca-agent-aws Claude key, the OpenAI key, the Cohere production key
and the Neo4j Aura values. `POSTGRES_PASSWORD` and `API_SECRET_KEY` (your owner
key) are generated; the owner key is copied to your clipboard.

### 6. First deploy
```powershell
.\scripts\aws\deploy.ps1
```
It builds both images here (the frontend in public mode), pushes them to ECR
and deploys over Session Manager, then prints the public link. Open it, try a
sample as a visitor, then **Owner sign-in** with your key and **Feature** the
analyses you want everyone to see.

### 7. Check "done when"
```powershell
.\scripts\aws\verify.ps1
```
It checks that the only inbound rule is port 80 from CloudFront, that direct
connections to the server fail (ports 80, 3000, 8000, 22, 5432), that the
public link serves the app and its API over HTTPS, that plain HTTP redirects,
that requests without a visitor ID are refused, and that Session Manager
reaches the server and the app is healthy on it.

### 8. Deploy from GitHub (short-lived credentials, no stored keys)
Once the code is on `main`, add these repository **variables** (Settings >
Secrets and variables > Actions > Variables), from `terraform output`:

| Variable | Terraform output |
|---|---|
| `AWS_REGION` | `region` |
| `AWS_ROLE_ARN` | `github_deploy_role_arn` |
| `EC2_INSTANCE_ID` | `instance_id` |
| `OPS_BUCKET` | `ops_bucket` |
| `ECR_REGISTRY` | `registry` |
| `PUBLIC_MODE` | `true` (or `false` with `public_access = false`) |

Then run the **Deploy to AWS** workflow (Actions tab > Run workflow). The role
only trusts workflows on this repository's `main` branch and can only push the
two images, upload deploy bundles and run commands on this server.

## Day to day

| Task | Command |
|---|---|
| Back up the database now | `.\scripts\aws\backup.ps1` |
| Restore a backup | `.\scripts\aws\restore.ps1 -Key backups/rootcause-<time>.dump` |
| Deploy local changes | `.\scripts\aws\deploy.ps1` |
| Take the demo offline (backs up first) / bring it back | `.\scripts\aws\stop.ps1` / `.\scripts\aws\start.ps1` |
| Change the daily limits | edit `terraform.tfvars`, `terraform apply`, then redeploy |
| Private mode instead | `public_access = false`, `terraform apply`, redeploy, then `.\scripts\aws\connect.ps1` |

Backups are `pg_dump` files in the S3 bucket under `backups/`, kept 30 days.
The containers restart by themselves when the server starts.

## Rebuild from Terraform

Rebuild the server without touching the backups, images or secrets (they live
in S3, ECR and Parameter Store, outside the server); the Elastic IP, and so the
CloudFront link, stays the same. Tested on 2026-11-29: the restored database
matched the old one row for row, and `verify.ps1` passed.

```powershell
.\scripts\aws\backup.ps1                  # note the key of the backup it lists
cd infra\terraform
terraform plan -replace="aws_instance.app" -out rootcause.tfplan
terraform apply rootcause.tfplan
cd ..\..
.\scripts\aws\deploy.ps1                  # waits for the new server's first boot (about a minute)
.\scripts\aws\restore.ps1 -Key backups/rootcause-<time>.dump   # asks you to type "restore"
.\scripts\aws\verify.ps1
```

The plan should show `2 to add, 1 to change, 2 to destroy`: the server and
its Elastic IP attachment are replaced, and the GitHub deploy role's policy is
updated to the new server. Nothing else should change.

The new server has a new instance ID. Update the `EC2_INSTANCE_ID` repository
variable in GitHub (`terraform output instance_id`) before the next **Deploy to
AWS** run. To redeploy exactly the images that were running instead of
building again, pass their tag: `.\scripts\aws\deploy.ps1 -Tag <tag>`.

`terraform destroy` removes everything except the backup bucket while it holds
backups (`force_destroy` is off, to protect them).
