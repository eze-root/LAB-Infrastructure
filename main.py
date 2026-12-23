# 逻辑：
# 1. 首先连接到远程服务器。获取对应的操作系统类型。然后传输对应的exporter到远程服务器。
# 2. 检查远程服务器上是否已经有exporter在运行，如果没有则启动它。
# 3. 启动SSH隧道，将远程服务器的端口映射到本地端口。
# 4. 如果SSH连接断开，则重新连接。

import os
import subprocess
import asyncio
import asyncssh
import tomllib

import logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logging.getLogger("asyncssh").setLevel(logging.CRITICAL)
logger = logging.getLogger(__name__)
logger.setLevel(logging.INFO)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

MAX_RETRY_SECONDS = 60
RETRY_START_SECONDS = 1


def normalize_os_arch(os_arch):
    mapping = {
        'linux-x86_64': 'linux-amd64',
        'linux-aarch64': 'linux-arm64',
        'darwin-x86_64': 'darwin-amd64',
        'darwin-arm64': 'darwin-arm64',
        'linux-amd64': 'linux-amd64',
        'linux-arm64': 'linux-arm64',
        'darwin-amd64': 'darwin-amd64',
    }
    if os_arch not in mapping:
        raise RuntimeError(f"Unsupported OS architecture: {os_arch}")
    return mapping[os_arch]


class RemoteServer:
    def __init__(self, host, user, private_key, ssh_port, local_port, remote_port, name, has_gpu=None):
        self.host = host
        self.user = user
        self.port = ssh_port
        self.private_key = private_key
        self.local_port = local_port
        self.remote_port = remote_port
        self.name = name
        self.os_arch = None
        self.has_gpu = has_gpu

    def get_exporter_for_running(self):
        if self.has_gpu:
            return ['node_exporter', 'nvidia_gpu_exporter']
        else:
            return ['node_exporter']

    @classmethod
    def _run_download(cls, script_name, param):
        script = os.path.join(BASE_DIR, 'bash_scripts', script_name)
        result = subprocess.run(
            ['bash', script, param], cwd=BASE_DIR, capture_output=True, text=True
        )
        if result.returncode != 0:
            raise RuntimeError(f"Failed to run {script_name} for {param}: {result.stderr}")
        logger.info("%s downloaded successfully for %s.", script_name, param)

    @classmethod
    def download_clash_exporter(cls, arch='linux-amd64'):
        cls._run_download('download_clash_exporter.sh', arch)

    @classmethod
    def download_node_exporter(cls, arch):
        cls._run_download('download_node_exporter.sh', arch)

    @classmethod
    def download_nvidia_gpu_exporter(cls, arch):
        # nvidia_gpu_exporter release assets use underscore-style names
        param = {
            'linux-amd64': 'linux_x86_64',
            'linux-arm64': 'linux_arm64',
        }.get(arch)
        if param is None:
            raise RuntimeError(f"Unsupported architecture for nvidia_gpu_exporter: {arch}")
        cls._run_download('download_nvidia_gpu_exporter.sh', param)

    def download_exporter_for_remote(self):
        os.makedirs(os.path.join(BASE_DIR, 'exporter'), exist_ok=True)
        for exporter in self.get_exporter_for_running():
            local_path = os.path.join(BASE_DIR, 'exporter', exporter, self.os_arch, exporter)
            if os.path.exists(local_path):
                logger.info("Exporter %s already present locally for %s, skipping download.", exporter, self.os_arch)
                continue
            if exporter == 'node_exporter':
                self.download_node_exporter(self.os_arch)
            elif exporter == 'nvidia_gpu_exporter':
                self.download_nvidia_gpu_exporter(self.os_arch)

    @staticmethod
    async def is_exporter_running(conn, exporter):
        result = await conn.run(f'pgrep -f "/tmp/exporter/{exporter}" > /dev/null', check=False)
        return result.exit_status == 0

    async def upload_exporter(self):
        async with asyncssh.connect(
            self.host, port=self.port, known_hosts=None, username=self.user, client_keys=[self.private_key]
        ) as conn:
            await conn.run('mkdir -p /tmp/exporter', check=True)
            for exporter in self.get_exporter_for_running():
                if await self.is_exporter_running(conn, exporter):
                    logger.info("Exporter already running on remote server %s. Skipping download.", self.name)
                    continue
                local_path = f'{BASE_DIR}/exporter/{exporter}/{self.os_arch}/{exporter}'
                remote_path = f'/tmp/exporter/{exporter}'
                await asyncssh.scp(local_path, (conn, remote_path))
                logger.info("Uploaded %s to remote server %s.", exporter, self.name)

    async def get_remote_os(self):
        if self.os_arch:
            return self.os_arch
        async with asyncssh.connect(
            self.host, port=self.port, username=self.user, known_hosts=None, client_keys=[self.private_key]
        ) as conn:
            result = await conn.run("echo $(uname -s | tr '[:upper:]' '[:lower:]')-$(uname -m)", check=True)
            self.os_arch = normalize_os_arch(result.stdout.strip())
            if self.has_gpu is None:
                has_gpu = await conn.run("nvidia-smi", check=False)
                self.has_gpu = has_gpu.exit_status == 0
                if not self.has_gpu:
                    logger.info("No NVIDIA GPU detected on %s (nvidia-smi failed).", self.name)
            return self.os_arch

    async def check_and_start_exporter(self):
        async with asyncssh.connect(
            self.host, port=self.port, username=self.user, known_hosts=None, client_keys=[self.private_key]
        ) as conn:
            for ind, exporter in enumerate(self.get_exporter_for_running()):
                if await self.is_exporter_running(conn, exporter):
                    logger.info("%s already running on remote server %s. Skipping start.", exporter, self.name)
                    continue

                port = self.remote_port + ind
                start_cmd = (
                    f'nohup /tmp/exporter/{exporter} --web.listen-address=127.0.0.1:{port} '
                    f'</dev/null > /tmp/{exporter}.log 2>&1 &'
                )
                logger.info("Starting exporter on %s with cmd: %s", self.name, start_cmd)
                await conn.run(start_cmd, check=False)

                await asyncio.sleep(RETRY_START_SECONDS)
                if await self.is_exporter_running(conn, exporter):
                    logger.info("%s started successfully on remote server %s.", exporter, self.name)
                else:
                    logger.error("Failed to start %s on remote server %s. Check /tmp/%s.log",
                                 exporter, self.name, exporter)

    async def start_single_tunnel(self, ind, exporter):
        retry = RETRY_START_SECONDS
        while True:
            try:
                logger.info("[%s] starting SSH tunnel for %s...", self.name, exporter)
                async with asyncssh.connect(
                    self.host, port=self.port, username=self.user, known_hosts=None, client_keys=[self.private_key]
                ) as conn:
                    local_port = self.local_port + ind
                    remote_port = self.remote_port + ind
                    listener = await conn.forward_local_port('', local_port, '127.0.0.1', remote_port)
                    await listener.wait_closed()
            except Exception as e:
                logger.warning("[%s] SSH tunnel for %s exited: %s. Reconnecting in %ds...",
                               self.name, exporter, e, retry)
                await asyncio.sleep(retry)
                retry = min(retry * 2, MAX_RETRY_SECONDS)

    async def start_ssh_tunnel(self):
        tasks = [
            asyncio.create_task(self.start_single_tunnel(ind, exporter))
            for ind, exporter in enumerate(self.get_exporter_for_running())
        ]
        await asyncio.gather(*tasks)

    async def run(self):
        # 上传exporter到远程服务器
        await self.upload_exporter()
        # 检查并启动exporter
        await self.check_and_start_exporter()
        # 打开转发的SSH隧道
        await self.start_ssh_tunnel()


async def main():
    with open(os.path.join(BASE_DIR, "servers.toml"), "rb") as f:
        config = tomllib.load(f)

    servers = []
    seen_local_ports = set()
    for server_cfg in config["servers"]:
        server = RemoteServer(
            host=server_cfg["host"],
            user=server_cfg["user"],
            private_key=os.path.expanduser(server_cfg.get("private_key", "~/.ssh/id_rsa")),
            ssh_port=server_cfg.get("ssh_port", 22),
            remote_port=server_cfg.get("remote_port", 9100),
            local_port=server_cfg["local_port"],
            name=server_cfg.get("name", f'{server_cfg["user"]}@{server_cfg["host"]}'),
            has_gpu=server_cfg.get("has_gpu", None),
        )
        if server.local_port in seen_local_ports:
            raise RuntimeError(
                f"Duplicate local_port {server.local_port} configured for server {server.name}.")
        seen_local_ports.add(server.local_port)

        await server.get_remote_os()
        server.download_exporter_for_remote()
        servers.append(server)

    tasks = [server.run() for server in servers]
    await asyncio.gather(*tasks)


if __name__ == "__main__":
    asyncio.run(main())
