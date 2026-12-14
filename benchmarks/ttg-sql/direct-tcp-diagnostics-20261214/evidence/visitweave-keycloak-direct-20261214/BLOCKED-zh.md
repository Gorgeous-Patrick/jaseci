# 直连已配置，等待端口放行

clarity3 141.212.48.138 -> clarity1 141.212.48.139:55436。新专用owner 0d384215，生产/旧DB未修改。PG监听已实际验证同时存在127.0.0.1:55436和141.212.48.139:55436；clarity1本机连接两者均成功，clarity3四秒TCP连接超时。UFW配置ENABLED=yes；读取完整规则的sudo -n提示需要密码，所以尚不能证明丢包发生在哪条具体规则上。

专用PG额外HBA仅允许clarity3/32+SCRAM。应用数据通道不使用SSH；SSH仅用于任务控制和归档。业务实验在admin create database前连接超时，0性能单元接受，不能报告直连性能。原controller退出1，所有源码哈希结束一致；专用PG已停止，无PID，未创建应用服务/隧道。额外网络诊断只短暂启动同owner并finally停止。

需要管理员在clarity1允许此来源到此端口，例如：
```sh
sudo ufw allow proto tcp from 141.212.48.138 to 141.212.48.139 port 55436
```
不需要关闭防火墙或允许任意来源；不要提供sudo密码给agent。完成后可新版本重试，旧失败证据保留。

证据：network-preflight.json、direct-network-diagnostic.json、firewall-readonly.json、native-v1.log、plan-v1/native/suite-index.json、对应lifecycle记录。已有SSH/分流结果均不改写。
