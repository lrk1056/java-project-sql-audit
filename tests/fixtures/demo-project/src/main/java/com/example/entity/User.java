package com.example.entity;

import com.baomidou.mybatisplus.annotation.TableName;
import com.baomidou.mybatisplus.annotation.TableField;

@TableName("t_user")
public class User {
    private Long id;
    @TableField("user_name")
    private String userName;
    private String email;
    private Integer gender;
}
