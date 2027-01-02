# 同一业务版本交付前后端两份镜像

> **状态　已取代**　[0021](0021-split-delivery-and-subtree-mounting.md)、[0022](0022-single-service-delivery-and-runtime-contract.md) 以宿主前端和独立后端交付取代双镜像绑定。见[发布指南](../releases/README.md)。

早期单镜像把网页与 Python 服务打在一起，无法独立启停。双镜像方案曾拆出 Nginx 提供网页、深链接与 SSE 代理，并用相同标签绑定两份镜像。这样既要维护额外容器，也要处理推送只完成一半的风险。

现在网页、深链接和同源代理由业务宿主负责。后端可交付源码部署包或单服务镜像，升级与回退不再要求配套前端镜像。
