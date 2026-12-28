from multiprocessing import freeze_support
import os
import sys

if __name__ == "__main__":
    freeze_support()
    # The bundled OpenSSL can point at the build machine's Python.framework.
    # Both desktop and gateway processes need a trust store on the user's Mac.
    if (sys.platform == "darwin" and "SSL_CERT_FILE" not in os.environ
            and "SSL_CERT_DIR" not in os.environ and os.path.isfile("/etc/ssl/cert.pem")):
        os.environ["SSL_CERT_FILE"] = "/etc/ssl/cert.pem"

    if len(sys.argv) == 3 and sys.argv[1] == "--review-gateway":
        from chaathans.review_image.gateway import main as gateway
        raise SystemExit(gateway(sys.argv[2]))
    from chaathans.cli import main

    raise SystemExit(main())
