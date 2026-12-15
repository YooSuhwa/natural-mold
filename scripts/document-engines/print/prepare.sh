#!/bin/bash
set -eu
mkdir -p /out /bootfs/{proc,sys,dev,new,bin}
cp /guest/boot/vmlinuz-* /out/kernel
cp /guest/bin/busybox /bootfs/bin/
cp /init /bootfs/init
chmod 755 /bootfs/init
cd /bootfs
k=$(ls /guest/lib/modules)
for name in virtio_pci virtio_blk ext4 virtio_rng;do
 modprobe -d /guest -S "$k" --show-depends "$name" |awk '/^insmod / {print $2}'
done |awk '!a[$0]++' | while read path; do
  base=$(basename "$path" |cut -d. -f1)
  case "$path" in
    *.xz) xz -dc "$path" > "$base.ko";;
    *) cp "$path" "$base.ko";;
  esac
  echo "insmod /$base.ko" >> /bootfs/modules
done
touch /bootfs/modules
find . -print0|cpio --null -o -H newc >/out/start
rm -rf /guest/boot/* /guest/lib/modules/*
truncate -s 1800M /out/root.ext4
mkfs.ext4 -q -d /guest /out/root.ext4
