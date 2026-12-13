"""主账号启动参数与数据目录，必须在业务模块导入前加载。"""
import os
import sys


def parse_profile(argv, environ):
    args = [argv[0]]
    selected = None
    i = 1
    while i < len(argv):
        arg = argv[i]
        if arg == "--":
            args.extend(argv[i:])
            break
        if arg == "--profile" or arg.startswith("--profile="):
            if selected is not None:
                raise ValueError("--profile 不能重复指定")
            if arg == "--profile":
                i += 1
                if i >= len(argv):
                    raise ValueError("--profile 缺少账号代号")
                selected = argv[i]
            else:
                selected = arg.split("=", 1)[1]
        else:
            args.append(arg)
        i += 1
    selected = selected if selected is not None else environ.get("ZY_REMOTE_PROFILE", "default")
    if selected != "default":
        raise ValueError("此版本仅支持主账号 default")
    environ["ZY_REMOTE_PROFILE"] = selected
    argv[:] = args
    return selected


try:
    PROFILE = parse_profile(sys.argv, os.environ)
except ValueError as exc:
    raise SystemExit(str(exc))


def base_dir():
    return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "ZhongYuToolBox")


def scoped_name(name):
    return name


def profile_args():
    return ["--profile", PROFILE]


def output_dir(legacy):
    return legacy
