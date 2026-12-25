"""兼容原测试入口；入库语义已升级为版本发布。"""
from check_milvus_versions import run_checks

if __name__ == "__main__":
    run_checks()
