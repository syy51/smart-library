const { BASE } = require('./config');
if (!/^https:\/\//.test(BASE)) throw new Error('Configure HTTPS API base in utils/config.js');
function call(path, data={}, method='GET'){
  return new Promise((resolve,reject)=>{
    const token=wx.getStorageSync('library_token');
    wx.request({url:BASE+'/api/v4'+path,method,data,header:{'content-type':'application/x-www-form-urlencoded',...(token?{Authorization:'Bearer '+token}:{})},
      success:r=>{if(r.statusCode===401){wx.removeStorageSync('library_token');}
        if(r.statusCode>=200&&r.statusCode<300&&r.data&&r.data.ok)resolve(r.data);
        else reject(new Error((r.data&&r.data.message)||'请求失败 HTTP '+r.statusCode));},
      fail:()=>reject(new Error('网络连接失败，请检查后端部署和合法域名设置'))});
  });
}
function error(e){wx.showToast({title:e.message||'操作失败',icon:'none',duration:2600});}
module.exports={call,error,BASE};
