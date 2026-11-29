# Image signature fixture

Real output of `cosign sign` (cosign v2.4.1, the version the release workflow
installs) on an image in a local registry, with a throwaway key pair and
without a transparency log:

```sh
cosign generate-key-pair
cosign sign --key cosign.key --tlog-upload=false --allow-http-registry --yes \
    registry:5000/test/busybox@sha256:d82c2ab94640ded77cf76514ce6a84870761105058a4a9e51b05a8a79be97a6c
```

- `signature-manifest.json`: the signature manifest stored under the tag
  `sha256-<hex>.sig`; its one layer is the simple signing payload and carries
  the base64 signature in the annotation `dev.cosignproject.cosign/signature`;
- `payload.json`: that layer (simple signing payload) naming the signed
  manifest digest;
- `cosign.pub`: the public half of the key pair. The private key was deleted
  right after signing.

`tests/test_verify_signature.py` checks that `scripts/verify_signature.py`
accepts these files and refuses every change. Do not edit them: any change
breaks the signature.
