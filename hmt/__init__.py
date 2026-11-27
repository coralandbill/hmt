"""hmt — 医院公众号号源监听工具。

只做查询和提醒，不提交订单、不占号、不抢号。
"""

import warnings

# macOS 自带 Python 用 LibreSSL，urllib3 2.x 会刷一条无关紧要的警告
warnings.filterwarnings("ignore", message=".*NotOpenSSLWarning.*")

__version__ = "0.1.0"
