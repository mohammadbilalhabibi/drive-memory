# Infrastructure (Terraform)

The demo runs on one small AWS server in Frankfurt (eu-central-1). The setup is split in three
parts, so rebuilding the server never changes the demo's address:

| Folder | What it creates | Lives |
|---|---|---|
| `bootstrap/` | S3 bucket for the Terraform state of the other two (versioned, encrypted, no public access, TLS only) | once; its own state stays on the laptop |
| `base/` | the demo's public address (Elastic IP) and the image registry (ECR: scan on push, 5 newest images kept) | long |
| `app/` | network with one public subnet and no NAT, firewall (only 80 and 443 in), the server (Graviton t4g.micro, IMDSv2, encrypted disk), its role, a log group (14 days) and the deploy command; optionally a role for GitHub Actions | can be rebuilt or removed |

Nothing here holds a secret. The login secret goes into SSM Parameter Store by hand under
`/drivemem/`, never into Terraform state. The server has no SSH port; admin access goes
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

The server then has Docker, a swap file and logging to CloudWatch; the app is installed by the
deploy step.

## Remove

`terraform destroy` in `app`, then in `base`. To remove the state bucket as well, empty it
(all versions) in the S3 console, then `terraform destroy` in `bootstrap`.
