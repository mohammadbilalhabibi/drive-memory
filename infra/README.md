# Infrastructure (Terraform)

The demo runs on one small AWS server in Frankfurt (eu-central-1). The setup is split in three
parts, so rebuilding the server never changes the demo's address:

| Folder | What it creates | Lives |
|---|---|---|
| `bootstrap/` | S3 bucket for the Terraform state of the other two (versioned, encrypted, no public access, TLS only) | once; its own state stays on the laptop |
| `base/` | the demo's public address (Elastic IP) and the image registry (ECR: scan on push, 5 newest images kept) | long |
| `app/` | network with one public subnet and no NAT, firewall (only 80 and 443 in), the server (Graviton t4g.micro, IMDSv2, encrypted disk, Docker and a pinned Docker Compose), its role, a log group (14 days), the app's settings and the deploy command; optionally a role for GitHub Actions | can be rebuilt or removed |

Nothing here holds a secret. The app's settings are SSM parameters under `/drivemem/env/`:
Terraform writes those that are not secret (Bedrock and Nova Lite, prices, the site address);
the login secret is added by hand (below), so it never enters Terraform state. The server has no SSH port; admin access goes
through SSM Session Manager.

## What the server may do

- call Nova Lite through the EU inference profile only (so requests stay in EU regions),
- read parameters under `/drivemem/` only,
- pull its own image and write its own log group,
- run the SSM agent (Session Manager and the deploy command).

GitHub Actions (once `github_repository` is set) gets short-lived credentials from the `main`
branch only, and may push the image and start the deploy command on this server: nothing else.

## Cost

About $0.38 per day with t4g.micro: server, public address and disk (prices in
[docs/PLAN.md](../docs/PLAN.md)). The address costs $0.005 per hour also while no server uses
it. Model calls come on top and are limited by the daily message cap.

## Use

Sign in first (see [docs/aws_setup.md](../docs/aws_setup.md)):

```powershell
aws login --profile drivemem
$env:AWS_PROFILE = "drivemem"
```

Then, once, the state bucket. It also writes `infra/backend.hcl` (not in git), which holds the
bucket name:

```powershell
cd infra\bootstrap
terraform init
terraform apply
```

Then the address and registry, and the server:

```powershell
cd ..\base
terraform init -backend-config=..\backend.hcl
terraform apply
cd ..\app
terraform init -backend-config=..\backend.hcl
terraform plan -out=app.tfplan
terraform apply app.tfplan
```

The server then has Docker, Docker Compose, a swap file and logging to CloudWatch.

## Deploy

Once, the login secret, made from random bytes and never shown:

```powershell
aws ssm put-parameter --name /drivemem/env/JWT_SECRET --type SecureString `
    --value (.venv\Scripts\python -c "import secrets; print(secrets.token_urlsafe(48))")
```

Then, from the project folder, for each commit to put online:

```powershell
.\deploy\release.ps1
```

It builds the image for the server's ARM processor, pushes it to the registry under the git
commit, and starts the SSM command `drivemem-deploy`; about 10 minutes in all (measured 607 s,
most of it the build under emulation; 79 s of it is the deploy on the server). That command
writes `compose.yaml`, `deploy/Caddyfile` and the deploy script from this repository to
`/opt/drivemem`, and the script ([deploy/server.sh](../deploy/server.sh)) pulls the image,
writes the settings into a `.env` only root can read, and starts the containers once their
health checks pass. The image tag is the only input; what runs on the server is set by
Terraform.

Your own login (optional; there is no public sign-up). The script asks for a username and a
password, hashes the password on the laptop and stores only the hash in SSM; the next deploy
creates the account, with a copy of the example driver. Run it again to change the password:

```powershell
.venv\Scripts\python scripts\owner_account.py
.\deploy\release.ps1
```

Changing a server file (`compose.yaml`, the Caddyfile or `deploy/server.sh`) needs
`terraform apply` in `app` before the next deploy. Changing the first-boot script replaces the
server, which empties its database (the demo's guests start again).

The containers reach Bedrock with the server's role (IMDSv2, hop limit 2). That role can also
read the settings, so the boundary for the login secret is the server, not the container.

The container logs, including the API's access log with visitors' IP addresses, go to the
CloudWatch log group and are deleted there after 14 days. Docker also keeps a size-limited
copy on the server (its local cache, on by default) until a release replaces the containers;
`"cache-disabled": "true"` in the first-boot script's log options would turn it off, but
changing that script replaces the server.

Admin access without SSH, with the
[Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html):

```powershell
aws ssm start-session --target (terraform -chdir=infra/app output -raw instance_id)
```

## Remove

`terraform destroy` in `app`, then in `base` (a read-only `terraform plan -destroy` lists 25
and 3 resources; the registry is deleted with its images). The settings made by hand are not
in Terraform, so delete them too: the login secret and, if you made your own login, its two
parameters.

```powershell
aws ssm delete-parameter --name /drivemem/env/JWT_SECRET
aws ssm delete-parameters --names /drivemem/env/OWNER_USERNAME /drivemem/env/OWNER_PASSWORD_HASH
```

To remove the state bucket as well, empty it (all versions) in the S3 console, then
`terraform destroy` in `bootstrap`.
