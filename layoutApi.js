SELECT c.nvr_ip, c.channel_id, c.camera_name, c.camera_ip, c.serial,
       h.state, h::text AS health_row
FROM itsec_infra_nvr_camera_status c
LEFT JOIN itsec_camera_health h
  ON host(h.nvr_ip::inet) = host(c.nvr_ip::inet)
 AND h.channel_id::text = c.channel_id::text
WHERE host(c.camera_ip::inet) = '10.x.x.x';