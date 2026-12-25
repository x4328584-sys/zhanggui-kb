"""兼容原真实验收入口，执行版本发布和故障保护测试。"""
from check_milvus_versions_live import main

if __name__ == "__main__":
    raise SystemExit(main())
