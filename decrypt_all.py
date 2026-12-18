import getpass
import os
import subprocess

# Same value as gpg.password in backend/settings.json
password = os.environ.get("GPG_PASSWORD") or getpass.getpass("GPG password: ")

for file in os.listdir("."):
    if file.endswith(".gpg"):
        args = ["gpg", "--batch", "--yes", "--passphrase", password, "-o", file.split(".gpg")[0], "-d", file]
        subprocess.call(args, shell=True)
