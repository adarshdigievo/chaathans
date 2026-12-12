from multiprocessing import freeze_support

if __name__ == "__main__":
    freeze_support()
    import sys
    if len(sys.argv) == 3 and sys.argv[1] == "--review-gateway":
        from chaathans.review_image.gateway import main as gateway
        raise SystemExit(gateway(sys.argv[2]))
    from chaathans.cli import main

    raise SystemExit(main())
