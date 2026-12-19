# AWS account setup (done once, by the project owner)

About 30-45 minutes. Never share a password, a one-time code or an access key with anyone,
also not in a chat. No step here creates access keys: the laptop gets short-lived logins only.

The 6-month Free plan starts on the day of sign-up, so do this when the next steps can follow.

## 1. Tools on the laptop

In PowerShell (Windows may ask for permission to install):

```powershell
winget install --id Amazon.AWSCLI -e
winget install --id Hashicorp.Terraform -e
```

Close and reopen the terminal, then check: `aws --version` and `terraform -version`.

## 2. Create the account

1. Open https://aws.amazon.com and choose **Create an AWS account**.
2. Email address and account name (for example `drive-memory`); confirm the code sent by email;
   choose a long, unique password for this "root user" and keep it in a password manager.
3. **Account plan: choose the Free plan.** It cannot charge the card. After 6 months, or when
   the credits are used up, it must be upgraded or AWS closes the account (90 days to recover).
4. Contact details: personal account, your real address.
5. Payment card: needed for identity checks; a small test amount may appear and go away.
6. Phone check (SMS or call), then the **Basic support** plan (free).

Activation can take a few minutes, rarely up to a day; AWS sends an email.

## 3. Protect the root user

1. Sign in at https://console.aws.amazon.com as **Root user**.
2. Top right: your account name -> **Security credentials** -> **Assign MFA device**.
3. Choose **Passkey or security key** or **Authenticator app** (for example Microsoft or Google
   Authenticator) and follow the steps.
4. On the same page: do **not** create access keys.

After this step the root user is only used for billing and account settings.

## 4. Region and budget alerts

1. Top right of the console, choose the region **Europe (Frankfurt) eu-central-1**.
2. Search bar: **Budgets** -> **Create budget** -> **Customize (advanced)** -> **Cost budget**.
3. Name `drive-memory-monthly`, period **Monthly**, amount **15** USD.
4. Alerts (all on **Actual** costs, sent to your email):
   - 33 % of budget (about $5)
   - 100 % ($15)
   - 200 % ($30)
5. Create. The budget counts usage before credits, so an email means credits are being used
   faster than planned, not that the card was charged.

The **Billing and Cost Management** home page shows the credits left and the Free plan end date.

## 5. An everyday admin user (IAM user)

**Do not enable IAM Identity Center or AWS Organizations on a Free plan account.** Enabling
Identity Center creates an organization, and AWS then upgrades the account to the paid plan
and the Free Tier credits may no longer be usable (AWS Free Tier terms). An earlier version of
this guide said to enable it; that is how this project's account was upgraded.

1. Search bar: **IAM** -> **Users** -> **Create user**: a username, tick **Provide user access
   to the AWS Management Console**, **I want to create an IAM user**, a custom password, untick
   "must create a new password".
2. Permissions: **Attach policies directly** -> **AdministratorAccess** -> create.
3. IAM -> **Users** -> your user -> **Security credentials** -> **Assign MFA device**.
4. IAM **Dashboard**: copy the **Sign-in URL for IAM users** (not secret). From now on sign in
   there as this user, not as root. Do not create access keys.

## 6. Log in from the laptop

```powershell
aws login --profile drivemem
```

The browser opens: sign in as the IAM user from step 5. If the CLI asks for a region, answer
`eu-central-1`. The CLI gets temporary credentials from that console sign-in and renews them
itself; no key is stored. The sign-in itself runs out after some hours, and AWS then answers
"Your session has expired". Run the same command again and wait until it ends and the
PowerShell prompt is back, then run the check below: confirming in the browser alone does not
renew it.

Check it:

```powershell
aws sts get-caller-identity --profile drivemem
```

It prints your account number and your user (it must end in `user/<name>`, not `root`).

**If your account already has IAM Identity Center** (an earlier version of this guide), its
users are not IAM users: the "IAM user sign in" page rejects them. Log in through Identity
Center instead; it is free and also stores no key:

```powershell
aws configure sso
```

| Question | Answer |
|---|---|
| SSO session name | `drivemem` |
| SSO start URL | IAM Identity Center -> Dashboard -> **AWS access portal URL** |
| SSO region | `eu-central-1` |
| SSO registration scopes | press Enter |
| (browser opens) | sign in as your Identity Center user, approve |
| Account / role | your account, `AdministratorAccess` |
| Default client Region | `eu-central-1` |
| CLI default output format | `json` |
| Profile name | `drivemem` |

The login lasts 8 hours; afterwards run `aws sso login --profile drivemem`.

## 7. (Optional) Ask for a higher Bedrock limit

New accounts may call each Bedrock model only 20 times per minute (the AWS default is
400). One planned trip takes up to 8 calls, so all visitors together can plan about two
trips a minute. The project stays at 20 for now: the evaluations pace themselves
(`--rpm 18`) and the demo has a daily message cap. If the demo gets busy, note that this
limit cannot be raised in Service Quotas ("not adjustable"); it needs a support case,
which is free on the Basic plan:

1. AWS console -> **Support** -> **Support Center** -> **Create case**.
2. Choose **Looking for service quota increases?** (or case type *Service limit increase*).
3. Service **Amazon Bedrock**, Region **Europe (Frankfurt)**, quota
   *Cross-region model inference requests per minute for Amazon Nova Lite* (`L-89F8391A`),
   new value **200**.
4. Say what it is for (a small demo on one server, capped at 300 messages a day) and submit.

Check the result with:

```powershell
aws service-quotas get-service-quota --service-code bedrock --quota-code L-89F8391A --region eu-central-1 --profile drivemem --query Quota.Value
```

## What was done next (with the owner's approval)

1. The AI model on Amazon Bedrock was chosen by measuring it on the development drivers
   (Nova Lite; see docs/PLAN.md, stage 6 step 2).
2. Terraform created the server, the image registry and the permissions (estimated about
   $11.61 per month with the 1 GB server, paid from the credits; real costs follow in step 8).
3. The demo went live over HTTPS on 19 Dec 2026; `terraform destroy` can remove everything
   again (not tested yet).
