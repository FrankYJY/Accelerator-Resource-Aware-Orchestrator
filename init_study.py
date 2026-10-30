# init_study.py
import optuna


def create_study():
    # 使用 SQLite 作为共享存储，也可以换成 MySQL/PostgreSQL
    storage_url = "sqlite:///optuna_study.db"
    study_name = "my_hpo_study"

    # 创建 study（如果已存在则加载）
    study = optuna.create_study(
        study_name=study_name,
        storage=storage_url,
        direction="maximize",  # 根据你的 KPI 方向选择
        load_if_exists=True
    )

    print(f"Study created/loaded: {study_name}")
    print(f"Storage: {storage_url}")
    return study


if __name__ == "__main__":
    create_study()
