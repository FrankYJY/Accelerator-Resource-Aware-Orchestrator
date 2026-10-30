# optuna_objective.py
import torch
from pathlib import Path
import sys
from loguru import logger
import optuna


sys.path.append('../../')


from project_yjy.common_utils.experience_folder_name_generator import get_experiment_folder_name
from project_yjy.common_utils.local_file_parallelable_rw.lock_file_advanced_v2 import AdvancedConcurrentExcelWriter
from project_yjy.train.explore_attention_mask import run_train


def suggest_hyperparameters(trial, config):
    """
    完整的超参数建议，包含损失函数的正确逻辑
    """

    # ==================== 模型架构 ====================
    config.EMBED_DIM = trial.suggest_categorical('EMBED_DIM', [64, 128, 256])
    config.HIDDEN_DIM = trial.suggest_int('HIDDEN_DIM', 128, 512, step=64)
    config.N_LAYERS = trial.suggest_int('N_LAYERS', 2, 4)
    config.MAX_LEN = trial.suggest_categorical('MAX_LEN', [64, 128])

    # ==================== 训练参数 ====================
    config.LR = trial.suggest_float('LR', 1e-5, 1e-2, log=True)
    config.BATCH_SIZE = trial.suggest_categorical('BATCH_SIZE', [32, 64, 128])
    config.EPOCHS = trial.suggest_int('EPOCHS', 50, 100, step=10)
    config.PATIENCE = trial.suggest_int('PATIENCE', 7, 20, step=3)

    # ==================== 预训练参数 ====================
    config.MLM_MASK_PROB = trial.suggest_float('MLM_MASK_PROB', 0.15, 0.35, step=0.05)
    config.PRETRAIN_LR = trial.suggest_float('PRETRAIN_LR', 1e-4, 1e-2, log=True)

    # ==================== 下游参数 ====================
    config.CLS_LR = trial.suggest_float('CLS_LR', 1e-5, 1e-2, log=True)
    config.CLS_EPOCHS = trial.suggest_int('CLS_EPOCHS', 30, 80, step=10)
    config.CLS_PATIENCE = trial.suggest_int('CLS_PATIENCE', 10, 30, step=5)

    # ==================== 损失函数配置（互斥逻辑） ====================
    config = suggest_loss_config_compact(trial, config)

    # ==================== 冻结策略 ====================
    config.DOWNSTREAM_FROZEN_FIRE_STRATEGY = trial.suggest_categorical(
        'FROZEN_STRATEGY',
        ['fully_finetune', 'freeze_backbone']
    )

    # ==================== 数据配置 ====================
    # config.SAMPLE_RATIO = trial.suggest_float('SAMPLE_RATIO', 0.5, 1.0, step=0.1)

    # ==================== 预处理方法和其他配置有依赖关系 ====================
    # 第一层：选择预处理方法
    preprocessor_method = trial.suggest_categorical('PREPROCESSOR_METHOD', [
        'yjy_relative_time',
        'yjy_relative_time_padded',
        'zwy_diff_padded_fix_truncate',
        'zwy_v2_diff_padded'  # 有精度裁剪问题的版本
    ])

    config.PREPROCESSOR_METHOD = preprocessor_method

    # 第二层：根据预处理方法决定是否可以使用 Elastic Dataloader
    if preprocessor_method == 'yjy_relative_time' or preprocessor_method == 'yjy_relative_time_padded':
        # yjy_relative_time 必须使用 Elastic Dataloader
        config.USE_ELASTIC_DATALOADER = True
        # 记录到 trial 说明原因
        trial.set_user_attr('elastic_dataloader_reason', 'yjy_relative_time incompatible')

    else:
        # 其他预处理方法可以选择是否使用 Elastic Dataloader
        config.USE_ELASTIC_DATALOADER = trial.suggest_categorical('USE_ELASTIC_DATALOADER', [True, False])


    return config


def suggest_loss_config_compact(trial, config):
    """
    紧凑版本的损失函数配置，避免无效组合
    """

    # 使用单个 categorical 参数表示所有有效组合
    loss_strategy = trial.suggest_categorical('loss_strategy', [
        'focal_loss',  # Focal Loss
        'balanced_ce',  # Balanced CE
        'balanced_ce_smooth',  # Balanced CE + Label Smoothing
        'standard_ce',  # Standard CE
        'standard_ce_smooth',  # Standard CE + Label Smoothing
    ])

    # 根据策略设置配置
    if loss_strategy == 'focal_loss':
        config.CLS_OPTIMIZER_USE_FOCAL_LOSS = True
        config.CLS_OPTIMIZER_LOSS_LEVEL_BALANCE = False
        config.CLS_OPTIMIZER_USE_CENT_LABEL_SMOOTHING_01 = False
        config.FOCAL_GAMMA = trial.suggest_float('focal_gamma', 1.0, 5.0, step=0.5)

    elif loss_strategy == 'balanced_ce':
        config.CLS_OPTIMIZER_USE_FOCAL_LOSS = False
        config.CLS_OPTIMIZER_LOSS_LEVEL_BALANCE = True
        config.CLS_OPTIMIZER_USE_CENT_LABEL_SMOOTHING_01 = False

    elif loss_strategy == 'balanced_ce_smooth':
        config.CLS_OPTIMIZER_USE_FOCAL_LOSS = False
        config.CLS_OPTIMIZER_LOSS_LEVEL_BALANCE = True
        config.CLS_OPTIMIZER_USE_CENT_LABEL_SMOOTHING_01 = True
        config.LABEL_SMOOTHING_VALUE = trial.suggest_float('label_smoothing_value', 0.05, 0.15, step=0.05)

    elif loss_strategy == 'standard_ce':
        config.CLS_OPTIMIZER_USE_FOCAL_LOSS = False
        config.CLS_OPTIMIZER_LOSS_LEVEL_BALANCE = False
        config.CLS_OPTIMIZER_USE_CENT_LABEL_SMOOTHING_01 = False

    else:  # 'standard_ce_smooth'
        config.CLS_OPTIMIZER_USE_FOCAL_LOSS = False
        config.CLS_OPTIMIZER_LOSS_LEVEL_BALANCE = False
        config.CLS_OPTIMIZER_USE_CENT_LABEL_SMOOTHING_01 = True
        config.LABEL_SMOOTHING_VALUE = trial.suggest_float('label_smoothing_value', 0.05, 0.15, step=0.05)

    return config

def objective(trial, gpu_id: int, output_base_dir: str = "../../outputs_massive"):
    """
    Optuna 目标函数
    trial: Optuna 试验对象，用于建议超参数
    gpu_id: 指定使用的 GPU 编号
    output_base_dir: 输出根目录
    """
    # 设置单卡
    # 选项1: 如果在worker外调用时没有设置环境visible变量, 则当前进程可以看所有卡, 则需要指定当前gpu号
    # torch.cuda.set_device(gpu_id)
    # device_str = f"cuda:{gpu_id}"

    # 选项2(不推荐): 设置环境visible变量也可以在worker内部根据外面传进来的指定id设置环境变量, 注意必须在import torch之前设置否则环境变量不应用
    # 此代码放置于worker中, 设置环境变量，确保 PyTorch 只看到指定的 GPU
    # os.environ["CUDA_VISIBLE_DEVICES"] = str(gpu_id)
    # print(f"Worker starting on GPU {gpu_id}, connecting to study {study_name}")

    # 选项3: 如果在worker外调用时设置环境visible变量, 则当前进程只能看到外围指定的卡, 则不需要参考传入的id,现在只能看见cuda:0, 这是标准做法, 需要时gpu_id可以是被动的使用如用于记录日志
    device_str = f"cuda"

    # 2. 定义超参数搜索空间
    #    根据你的实际参数修改这里
    # params = {
    #     'learning_rate': trial.suggest_float('lr', 1e-5, 1e-1, log=True),
    #     'batch_size': trial.suggest_categorical('batch_size', [16, 32, 64, 128]),
    #     # 'mask_probability': trial.suggest_float('mask_prob', 0.1, 0.5),
    #     # 添加其他需要调优的超参数
    # }

    # 3. 创建唯一的输出文件夹
    automatically_time_folder_name = get_experiment_folder_name()
    output_root_path_obj = Path(output_base_dir) / automatically_time_folder_name
    output_current_stage_path_obj = output_root_path_obj / "train"
    output_current_stage_path_obj.mkdir(parents=True, exist_ok=True)

    # 配置日志（仅记录到文件，避免干扰）
    loguru_output_file_path_obj = output_current_stage_path_obj / f'execute_log.log'
    loguru_logger_level = "DEBUG"
    logger.add(loguru_output_file_path_obj, level=loguru_logger_level, mode="w")

    # 4. 将超参数合并到 config 中
    #    根据你的 config 结构修改这里
    '''-----加载配置文件-----'''
    from configs import config_yjy as config

    """-----框架自动修改配置, 在模版配置文件上修改-----"""
    config = suggest_hyperparameters(trial, config)


    # 5. 运行训练（捕获显存溢出异常）
    try:
        from project_yjy.common_utils.local_file_parallelable_rw.singleton_dict import singleton_dict_flat
        singleton_dict_flat.clear()
        '''-----最终决定项打印与记录-----'''
        singleton_dict_flat['结果文件夹'] = output_current_stage_path_obj
        logger.info(f"当前日志记录于{loguru_output_file_path_obj}")



        # 调用你原有的训练函数，让它返回验证集的最佳 KPI
        '''-----主函数入口-----'''
        best_val_score = run_train(config, output_current_stage_path_obj, device_str)

        # 记录结果到汇总文件
        from project_yjy.common_utils.local_file_parallelable_rw.singleton_dict import singleton_dict_flat
        advanced_writer = AdvancedConcurrentExcelWriter('multi_aggregate1.xlsx', batch_size=3)
        success = advanced_writer.add_record(singleton_dict_flat, immediate=True)
        logger.info(f'统一记录{success=}')

        # 清理：删除临时文件夹（可选）
        # import shutil; shutil.rmtree(output_root_path_obj)

        return best_val_score

    except torch.cuda.OutOfMemoryError as e:
        logger.error(f"Trial {trial.number} - OOM on GPU {gpu_id}: {e}, pruning.")
        # 状态变成 PRUNED,不计入 COMPLETE
        raise optuna.TrialPruned()
    except Exception as e:
        logger.error(f"Trial {trial.number} - Failed: {e}")
        logger.error(singleton_dict_flat)  # 并发, 日志混乱, 如果有问题, 需要能直接打印出错的配置, 才能本地复现检查
        # 不要捕获,自然变成 FAIL
        raise
        # return -float('inf')
