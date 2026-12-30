#![cfg_attr(target_os = "windows", windows_subsystem = "windows")]

fn main() {
    // 1. 初始化 rustls ring CryptoProvider（避免 rustls 0.23 未选默认 provider 报错）
    let _ = rustls::crypto::ring::default_provider().install_default();

    // 2. 若由自更新流程拉起，必须在初始化单实例锁前同步等待旧进程退出，防止新进程被单实例误杀
    let wait_pid = car_music_sync_tool_lib::updater::parse_wait_pid_from_args(std::env::args());
    if wait_pid > 0 {
        car_music_sync_tool_lib::updater::wait_for_parent_exit(wait_pid, 15.0);
    }

    car_music_sync_tool_lib::run();
}
