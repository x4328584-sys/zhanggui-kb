"""掌柜智库：任务分发和 PDF 结构化解析，处理到 Markdown 即停止。"""

from pathlib import Path
from typing import Literal
import math
import shutil
import subprocess
import tempfile
import time
import uuid

from state import WorkflowState, validate_task_id
from workflow_logging import logger, log_step


def validate_source(file_path: str | Path) -> Path:
    """检查本地文件，返回绝对路径；PDF 额外验证文件头。"""
    source = Path(file_path).expanduser().resolve(strict=True)
    if not source.is_file():
        raise ValueError(f"输入必须是文件：{source}")
    if source.suffix.lower() not in {".pdf", ".md", ".markdown"}:
        raise ValueError("仅支持 .pdf、.md、.markdown 文件")
    if source.stat().st_size == 0:
        raise ValueError(f"文件为空：{source}")
    if source.suffix.lower() == ".pdf":
        with source.open("rb") as stream:
            if not stream.read(1024).lstrip().startswith(b"%PDF-"):
                raise ValueError(f"文件没有有效的 PDF 文件头：{source}")
    return source


@log_step
def dispatch_task(state: WorkflowState) -> dict[str, object]:
    """节点 1：生成或保留任务编号，返回规范化路径与类型，交给 LangGraph 合并。"""
    task_id = validate_task_id(state["task_id"]) if "task_id" in state else uuid.uuid4().hex
    logger.info("[dispatch_task] 任务编号已准备 | 使用传入编号=%s", "task_id" in state)
    source_path = state.get("source_path")
    if not isinstance(source_path, (str, Path)) or not str(source_path).strip():
        raise ValueError("工作流状态必须提供有效的 source_path")
    source = validate_source(source_path)
    logger.info("[dispatch_task] 输入已验证 | 类型=%s | 字节数=%d", source.suffix.lower(), source.stat().st_size)
    return {
        "task_id": task_id,
        "source_path": source,
        "file_type": "pdf" if source.suffix.lower() == ".pdf" else "markdown",
    }


def read_markdown_text(file_path: str | Path) -> str:
    """底层文件工具：检查并读取 Markdown 文本，不创建或修改工作流状态。"""
    source = validate_source(file_path)
    if source.suffix.lower() not in {".md", ".markdown"}:
        raise ValueError("read_markdown_text 只接受 Markdown 文件")
    with source.open("r", encoding="utf-8-sig", newline="") as stream:
        markdown = stream.read()
    if not markdown.strip():
        raise ValueError(f"Markdown 没有有效正文：{source}")
    return markdown


@log_step
def read_markdown(state: WorkflowState) -> dict[str, object]:
    """Markdown 节点：返回正文和资源字段，不改动原状态。"""
    source = validate_source(state["source_path"])
    markdown = read_markdown_text(source)
    logger.info("[read_markdown] 读取完成 | 正文字符数=%d", len(markdown))
    return {
        "markdown": markdown,
        "markdown_path": source,
        "asset_base_dir": source.parent,
    }


@log_step
def parse_pdf(
    state: WorkflowState,
    output_dir: str | Path = "outputs",
    *,
    mineru_executable: str = "mineru-kit",
    timeout_seconds: float = 1800,
    tier: Literal["basic", "standard"] = "basic",
    api_url: str | None = None,
    api_key: str = "",
) -> dict[str, object]:
    """PDF 节点：默认 basic，成功后返回正文与资源字段更新。"""
    source = validate_source(state["source_path"])
    if source.suffix.lower() != ".pdf":
        raise ValueError("parse_pdf 只接受 PDF 文件")
    if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
        raise ValueError("解析超时必须是有限的正数")
    if tier not in {"basic", "standard"}:
        raise ValueError("解析档位仅支持 basic 或 standard")
    logger.info("[parse_pdf] 解析方式=%s | tier=%s | 等待上限=%.1fs", "API" if api_url else "本地引擎", tier, timeout_seconds)
    if api_url:
        from mineru_api import parse_remote_pdf

        markdown_path = parse_remote_pdf(
            source, output_dir, api_url=api_url, api_key=api_key,
            tier=tier, timeout_seconds=timeout_seconds,
        )
        markdown = read_markdown_text(markdown_path)
        logger.info("[parse_pdf] 结果读取完成 | 字符数=%d | 输出=%s", len(markdown), markdown_path)
        return {
            "markdown": markdown,
            "markdown_path": markdown_path,
            "asset_base_dir": markdown_path.parent,
        }
    executable = shutil.which(mineru_executable)
    if executable is None:
        raise RuntimeError(
            "找不到 MinerU 4.x 的 mineru-kit。请安装解析引擎，"
            "或通过 mineru_executable 指定可执行文件路径。"
        )

    root = Path(output_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    # 每次使用独立目录，避免同名文件覆盖或读到旧解析结果。
    run_dir = Path(tempfile.mkdtemp(prefix="pdf_", dir=root))
    markdown_path = run_dir / "document.md"
    log_path = run_dir / "mineru.log"
    command = [
        executable, "parse", str(source),
        "-o", str(markdown_path), "--tier", tier, "--pages", "all",
    ]
    logger.info("[parse_pdf] 启动本地引擎 | 引擎日志=%s", log_path)
    started = time.monotonic()
    stage, code = "start_failed", "none"
    try:
        subprocess.run(
            command,
            check=True,
            timeout=timeout_seconds,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        stage, code = "complete", 0
    except subprocess.TimeoutExpired:
        stage = "timeout"
        raise RuntimeError(f"PDF 解析超过 {timeout_seconds} 秒，日志：{log_path}") from None
    except subprocess.CalledProcessError as exc:
        stage, code = "failed", exc.returncode
        raise RuntimeError(f"MinerU 解析失败（退出码 {code}），日志：{log_path}") from None
    except OSError:
        raise RuntimeError(f"无法启动 MinerU，日志：{log_path}") from None
    finally:
        elapsed = int((time.monotonic() - started) * 1000)
        try:
            log_path.write_text(f"stage={stage} exit_code={code} elapsed_ms={elapsed}\n", encoding="utf8")
        except OSError as exc:
            logger.warning("[parse_pdf] 引擎摘要写入失败 | 类型=%s | 位置=nodes.py:%d",
                           type(exc).__name__, exc.__traceback__.tb_lineno)

    if not markdown_path.is_file():
        raise RuntimeError(f"MinerU 未生成预期的 document.md，日志：{log_path}")
    try:
        markdown = read_markdown_text(markdown_path)
    except (ValueError, OSError) as exc:
        raise RuntimeError(f"MinerU 输出的 Markdown 无法使用，日志：{log_path}") from exc
    logger.info("[parse_pdf] 结果读取完成 | 字符数=%d | 输出=%s", len(markdown), markdown_path)
    return {
        "markdown": markdown,
        "markdown_path": markdown_path,
        "asset_base_dir": markdown_path.parent,
    }
