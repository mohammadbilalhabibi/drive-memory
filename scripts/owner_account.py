"""Make or change your own login for the live demo (run on the laptop, signed in to AWS).

    .venv\\Scripts\\python scripts\\owner_account.py

Asks for a username and a password (typed twice, not shown). The password is hashed here
with Argon2; only the username and the hash are stored in SSM Parameter Store, never the
password. The next deploy (.\\deploy\\release.ps1) creates the account on the server, with a
copy of the example driver, or gives it the new password.
"""

import argparse
import getpass
import sys

import boto3

from drivemem.api.accounts import MIN_PASSWORD
from drivemem.api.owner import owner_parameters


def main() -> None:
    """Ask, hash, store."""
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--profile", default="drivemem", help="AWS CLI profile")
    parser.add_argument("--region", default="eu-central-1")
    args = parser.parse_args()

    username = input("Username (3-40 characters: a-z 0-9 _ . -): ").strip().lower()
    password = getpass.getpass(f"Password (at least {MIN_PASSWORD} characters, not shown): ")
    if getpass.getpass("The same password again: ") != password:
        sys.exit("The two passwords differ; nothing was stored.")
    try:
        parameters = owner_parameters(username, password)
    except ValueError as error:
        sys.exit(f"{error}; nothing was stored.")
    del password

    ssm = boto3.Session(profile_name=args.profile, region_name=args.region).client("ssm")
    for name, (value, kind) in parameters.items():
        ssm.put_parameter(Name=name, Value=value, Type=kind, Overwrite=True)
    print(f"Stored the username '{username}' and a hash of the password (not the password).")
    print(r"Deploy to apply it: .\deploy\release.ps1")


if __name__ == "__main__":
    main()
