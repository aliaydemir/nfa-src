#!/bin/bash
# Let the web pages work in the Ansible project: open-project.sh DIRECTORY ACCOUNT
#
# install.sh and Setup call it as the account NFA runs as; ACCOUNT is the one of
# the web server. What belongs to a group of ACCOUNT becomes writable for that
# group. Any other group, "domain users" of a company or the one of a team, gets
# nothing: there the right goes to ACCOUNT alone, by ACL.
# Never opened: a home directory, what a deploy keeps in backups/, private keys,
# which ssh does not use once others can read them, and a private password of the
# vault, which a commit on the page would take into git.
export LC_ALL=C.UTF-8 LANGUAGE=  # not the language of the server: in Turkish, [a-z] has no "i"
set -u
project=${1:?} account=${2:?}
cd -P -- "$project" || exit 1
if [[ "$(cd -P -- "${HOME:-/nonexistent}" 2>/dev/null && pwd)/" == "${PWD%/}"/* ]]; then
    echo "[!] $PWD is a home directory, or one is in it: it stays closed to $account" >&2
    exit 1
fi

ours=(-false)
for gid in $(id -G "$account"); do ours+=(-o -gid "$gid"); done
all=(find . -path './backups/*' -prune -o ! -type l)
while IFS= read -r -d '' key; do
    all+=(! -samefile "$key")
done < <(find . -path ./backups -prune -o -type f ! -perm /077 \
    -exec grep -lZ -e '^-----BEGIN .*PRIVATE KEY-----' {} + 2>/dev/null)
while IFS= read -r password; do
    password=${password/#\~/$HOME}
    [[ ! -f $password || $(stat -c %a -- "$password") != ?00 ]] || all+=(! -samefile "$password")
done < <(sed -nE 's/^[[:space:]]*vault_(password_file|identity_list)[[:space:]]*=//p' ansible.cfg 2>/dev/null |
    sed -E 's/;.*//' | tr ',' '\n' | sed -E 's/^[[:space:]]*([^@]*@)?//; s/[[:space:]]+$//')

{
    # X: a folder that cannot be entered is of no use. Only where it is missing: the kernel takes the s from a folder
    # with each chmod by an account that is not in its group, and the hooks of git run this after every pull
    "${all[@]}" \( "${ours[@]}" \) \( ! -perm -060 -o ! -perm -010 \( -type d -o -perm /0111 \) \) -exec chmod g+rwX {} +
    # New files get this group (s), too: that of their maker may be everybody's
    "${all[@]}" -type d \( "${ours[@]}" \) ! -perm -2000 -exec chmod g+s {} +
    "${all[@]}" -type d \( "${ours[@]}" \) -exec setfacl -d -m g::rwX {} +
    all+=(! \( "${ours[@]}" \))
    # Closed since the last time: the right of its group is still there, masked
    "${all[@]}" ! -perm /070 -exec setfacl -m g::- {} +
    # No x for a file that has none: Ansible starts an inventory that has one
    "${all[@]}" \( -type d -o -perm -100 \) -exec setfacl -m "u:$account:rwx" {} +
    "${all[@]}" ! -type d ! -perm -100 -exec setfacl -m "u:$account:rw,m::rw" {} +
    "${all[@]}" -type d -exec setfacl -d -m "u:$account:rwx,u:$(id -un):rwx" {} +
} 2>/dev/null
exit 0
