#!/bin/sh
# First boot of the trusted Debian image, before any repository is copied in.
set -eu
export DEBIAN_FRONTEND=noninteractive
printf 'Acquire::Languages "none";\nAcquire::IndexTargets::deb-src::Sources::DefaultEnabled "false";\n' >/etc/apt/apt.conf.d/90review
apt-get -q -o Acquire::Retries=3 update
apt-get -q -o Acquire::Retries=3 install -y --no-install-recommends build-essential git curl ca-certificates python3-venv python-is-python3 python3-dev openssh-server
case "$(uname -m)" in
  aarch64) node_arch=arm64; node_hash=2babb9eb5264860d540849f4b064a6fbdebcdc323657d9d382ce23d313fd5e09 ;;
  x86_64) node_arch=x64; node_hash=cdeb8670a0c81f51b4dc4ac61919f9b1ad917b304bf8221eb939570663d240f8 ;;
  *) exit 1 ;;
esac
curl -fsSL --retry 2 "https://nodejs.org/dist/v22.23.5/node-v22.23.5-linux-$node_arch.tar.xz" -o /tmp/node.tar.xz
echo "$node_hash  /tmp/node.tar.xz" | sha256sum -c -
tar -xJf /tmp/node.tar.xz -C /usr/local --strip-components=1
rm /tmp/node.tar.xz
python3 -m venv /opt/chaathans/tools
/opt/chaathans/tools/bin/pip install --disable-pip-version-check --no-deps --require-hashes -r /opt/chaathans/uv.txt
ln -sf /opt/chaathans/tools/bin/uv /usr/local/bin/uv
python3 -I /opt/chaathans/install.py
git config --system url."http://127.0.0.1:5319/git/".insteadOf https://github.com/
install -d -o reviewer -g reviewer -m 0700 /work
install -d -m 0755 /run/sshd
printf 'd /run/sshd 0755 root root -\n' >/etc/tmpfiles.d/chaathans-sshd.conf
systemctl disable --now ssh.socket ssh.service 2>/dev/null || true
systemctl enable review-ssh.socket
systemctl mask fstrim.timer systemd-networkd-wait-online.service
touch /etc/cloud/cloud-init.disabled
apt-get clean
node --version
uv --version
copilot --version
touch /var/lib/chaathans-ready
